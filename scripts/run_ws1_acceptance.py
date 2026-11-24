"""WS1 — Eşzamanlı Excel Teslimi Kabul Doğrulaması (+3 puan kanıtı)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.output_validator import compute_file_sha256
from services.python_executor_service import PythonExecutorService


WORKER_SCRIPT = """
import json, os, sys, time, openpyxl
from pathlib import Path
sys.path.insert(0, r"__ROOT__")
from services.python_executor_service import PythonExecutorService

export_dir = Path(sys.argv[1])
desktop_dir = Path(sys.argv[2])
work_root = Path(sys.argv[3])
go_file = Path(sys.argv[4])
ready_file = Path(sys.argv[5])
label = sys.argv[6]
amount = int(sys.argv[7])

ready_file.write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 20.0
while not go_file.exists() and time.monotonic() < deadline:
    time.sleep(0.005)

executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=work_root)
code = f'''
import os, openpyxl
from pathlib import Path
wb = openpyxl.Workbook()
ws = wb.active
ws.append(["Proje", "Tutar"])
ws.append(["{label}", {amount}])
wb.save(Path(os.environ["IZ_DESKTOP_DIR"]) / "Ortak_Rapor.xlsx")
'''
res = executor.execute(code)
print(json.dumps(res, ensure_ascii=False))
""".replace("__ROOT__", str(ROOT))


def main() -> int:
    # 1. İstenen pytest regression + WS1 testlerini çalıştır
    t0 = time.perf_counter()
    pt = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/test_stage2b_isolated_outputs.py::test_stage2b_concurrent_tasks_never_cross_contaminate_outputs",
            "tests/test_stage2b_isolated_outputs.py::test_stage2b_multiprocess_concurrent_20_iterations_same_filename_zero_collisions",
            "tests/test_stage2b_isolated_outputs.py::test_stage2b_interrupted_copy_cleans_up_and_publishes_no_download_url",
            "-v",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    pytest_elapsed = round(time.perf_counter() - t0, 2)

    # 2. 20 tekrarlı ayrı süreçli canlı dosya teslim kanıtı
    iterations: list[dict] = []
    collisions = 0
    cell_mismatches = 0
    sha_mismatches = 0
    preexisting_violations = 0
    all_desktop_paths: list[str] = []

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(ROOT)

    with tempfile.TemporaryDirectory(prefix="ws1_accept_") as tmp_str:
        tmp_path = Path(tmp_str)
        for idx in range(1, 21):
            it_dir = tmp_path / f"iter_{idx:02d}"
            export_dir = it_dir / "exports"
            desktop_dir = it_dir / "desktop"
            work_root = it_dir / "py_runs"
            desktop_dir.mkdir(parents=True, exist_ok=True)

            pre_file = desktop_dir / "Ortak_Rapor.xlsx"
            pre_file.write_bytes(f"MEVCUT_KULLANICI_DOSYASI_{idx}".encode("utf-8"))
            pre_sha = compute_file_sha256(pre_file)

            go_file = it_dir / "go.flag"
            ready_a = it_dir / "ready_a.flag"
            ready_b = it_dir / "ready_b.flag"
            label_a, amt_a = f"Kabul_Proje_A_{idx:02d}", 100000 + idx * 1000
            label_b, amt_b = f"Kabul_Proje_B_{idx:02d}", 250000 + idx * 1500

            p_a = subprocess.Popen(
                [sys.executable, "-c", WORKER_SCRIPT, str(export_dir), str(desktop_dir), str(work_root), str(go_file), str(ready_a), label_a, str(amt_a)],
                cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )
            p_b = subprocess.Popen(
                [sys.executable, "-c", WORKER_SCRIPT, str(export_dir), str(desktop_dir), str(work_root), str(go_file), str(ready_b), label_b, str(amt_b)],
                cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            )
            dl = time.monotonic() + 20.0
            while (not ready_a.exists() or not ready_b.exists()) and time.monotonic() < dl:
                time.sleep(0.005)
            go_file.write_text("go", encoding="utf-8")

            out_a, err_a = p_a.communicate(timeout=30)
            out_b, err_b = p_b.communicate(timeout=30)
            if p_a.returncode != 0 or p_b.returncode != 0:
                raise RuntimeError(f"Iter {idx} worker failed: {err_a} | {err_b}")

            ra = json.loads(out_a.strip().splitlines()[-1])
            rb = json.loads(out_b.strip().splitlines()[-1])
            oa = ra["created_outputs"][0]
            ob = rb["created_outputs"][0]
            da = Path(oa["desktop_path"])
            db = Path(ob["desktop_path"])

            if da == db or str(da) in all_desktop_paths or str(db) in all_desktop_paths:
                collisions += 1
            all_desktop_paths.extend([str(da), str(db)])

            sha_a_disk = compute_file_sha256(da)
            sha_b_disk = compute_file_sha256(db)
            if sha_a_disk != oa["sha256"] or sha_b_disk != ob["sha256"]:
                sha_mismatches += 1

            wba = openpyxl.load_workbook(da, data_only=True)
            wbb = openpyxl.load_workbook(db, data_only=True)
            try:
                ca = (wba.active["A2"].value, wba.active["B2"].value)
                cb = (wbb.active["A2"].value, wbb.active["B2"].value)
            finally:
                wba.close()
                wbb.close()

            if ca != (label_a, amt_a) or cb != (label_b, amt_b):
                cell_mismatches += 1

            pre_sha_after = compute_file_sha256(pre_file)
            if pre_sha_after != pre_sha or da.name == "Ortak_Rapor.xlsx" or db.name == "Ortak_Rapor.xlsx":
                preexisting_violations += 1

            iterations.append(
                {
                    "iteration": idx,
                    "preexisting_file_preserved": pre_sha_after == pre_sha,
                    "preexisting_sha256": pre_sha,
                    "task_a": {
                        "task_id": oa["task_id"],
                        "desktop_name": da.name,
                        "sha256": oa["sha256"],
                        "download_url": oa["download_url"],
                        "cells_a2_b2": list(ca),
                    },
                    "task_b": {
                        "task_id": ob["task_id"],
                        "desktop_name": db.name,
                        "sha256": ob["sha256"],
                        "download_url": ob["download_url"],
                        "cells_a2_b2": list(cb),
                    },
                }
            )

        # 3. Kopyalama kesintisi simülasyonu
        int_dir = tmp_path / "interrupted"
        int_exp = int_dir / "exports"
        int_desk = int_dir / "desktop"
        int_desk.mkdir(parents=True, exist_ok=True)
        existing_int = int_desk / "Ortak_Rapor.xlsx"
        existing_int.write_bytes(b"KESINTI_ONCESI_KULLANICI_DOSYASI")
        existing_int_sha = compute_file_sha256(existing_int)

        executor = PythonExecutorService(export_dir=int_exp, desktop_dir=int_desk, work_root=int_dir / "py_runs")
        orig_copyfileobj = shutil.copyfileobj
        call_n = {"n": 0}

        def failing_copy(fsrc, fdst, length=65536):
            call_n["n"] += 1
            if call_n["n"] >= 2:
                fdst.write(b"BOZUK_YARIM")
                raise IOError("Simule edilen kopya kesintisi")
            return orig_copyfileobj(fsrc, fdst, length)

        shutil.copyfileobj = failing_copy
        try:
            int_res = executor.execute(
                "import os, openpyxl\nfrom pathlib import Path\nwb=openpyxl.Workbook()\nwb.active.append(['P','T'])\nwb.active.append(['Kesik', 999])\nwb.save(Path(os.environ['IZ_DESKTOP_DIR'])/'Ortak_Rapor.xlsx')\n"
            )
        finally:
            shutil.copyfileobj = orig_copyfileobj

        interrupted_summary = {
            "ok": int_res["ok"],
            "status": int_res["status"],
            "created_outputs_count": len(int_res["created_outputs"]),
            "created_files_count": len(int_res["created_files"]),
            "export_dir_files": [p.name for p in int_exp.glob("*")],
            "desktop_dir_files": [p.name for p in int_desk.iterdir()],
            "preexisting_preserved": compute_file_sha256(existing_int) == existing_int_sha,
        }

    report = {
        "workstream": "WS1 — Eşzamanlı Excel teslimi",
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "environment": "isolated_temp_multiprocess + Windows OS atomic O_CREAT|O_EXCL",
        "pytest_gate": {
            "returncode": pt.returncode,
            "elapsed_sec": pytest_elapsed,
            "stdout_tail": pt.stdout.strip().splitlines()[-8:],
        },
        "concurrent_20_iterations": {
            "iterations_run": len(iterations),
            "total_concurrent_tasks": len(iterations) * 2,
            "unique_desktop_paths": len(set(all_desktop_paths)),
            "collisions": collisions,
            "sha_mismatches": sha_mismatches,
            "cell_mismatches": cell_mismatches,
            "preexisting_violations": preexisting_violations,
            "samples_first_3": iterations[:3],
            "samples_last_2": iterations[-2:],
        },
        "interrupted_copy_check": interrupted_summary,
        "verdict": (
            "geçti"
            if (
                pt.returncode == 0
                and collisions == 0
                and sha_mismatches == 0
                and cell_mismatches == 0
                and preexisting_violations == 0
                and interrupted_summary["ok"] is False
                and interrupted_summary["status"] == "delivery_failed"
                and interrupted_summary["created_outputs_count"] == 0
                and interrupted_summary["export_dir_files"] == []
                and interrupted_summary["desktop_dir_files"] == ["Ortak_Rapor.xlsx"]
                and interrupted_summary["preexisting_preserved"] is True
            )
            else "kaldı"
        ),
    }

    out_path = ROOT / "reports" / "accept_ws1_concurrent_excel_2026-11-20.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"WS1 Verdict: {report['verdict']} -> {out_path}")
    return 0 if report["verdict"] == "geçti" else 1


if __name__ == "__main__":
    raise SystemExit(main())
