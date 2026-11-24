"""İş Paketi 2B (B03, B04) — İzole Görev Klasörü, Doğrulanmış Dosya Yayımlama ve Eşzamanlılık Testleri."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import openpyxl

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.output_validator import compute_file_sha256, validate_output_file
from services.python_executor_service import PythonExecutorService
from tests.stage0_fixtures import build_stage0_synthetic_suite
from viewmodels.main_viewmodel import MainViewModel


def test_stage2b_failing_partial_pdf_never_publishes_and_records_diagnostics(tmp_path: Path):
    suite = build_stage0_synthetic_suite(tmp_path)
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")

    res = executor.execute(suite["failing_script"].read_text(encoding="utf-8"))
    assert res["ok"] is False
    assert res["status"] == "failed"
    assert res["created_outputs"] == []
    assert res["created_pdfs"] == []
    assert res["created_files"] == []
    assert res["retry_blocked_on_partial"] is True
    assert len(res["rejected_outputs"]) == 1
    assert res["rejected_outputs"][0]["file_name"] == "bozuk_yarim.pdf"
    assert Path(res["rejected_outputs"][0]["diagnostics_path"]).exists()

    # Gerçek masaüstü ve export klasörüne hiçbir dosya geçmemeli
    assert not (desktop_dir / "bozuk_yarim.pdf").exists()
    assert list(export_dir.glob("*")) == []

    manifest = json.loads(Path(res["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["status"] == "failed"
    assert manifest["outputs"] == []
    assert manifest["retry_blocked_on_partial"] is True


def test_stage2b_rejects_corrupt_empty_and_wrong_type_outputs_on_zero_exit(tmp_path: Path):
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")

    # 1. returncode=0 ama geçersiz PDF
    corrupt_pdf_code = """
import os
from pathlib import Path
(Path(os.environ["IZ_DESKTOP_DIR"]) / "bozuk.pdf").write_bytes(b"%PDF-1.4\\n%not-valid")
"""
    r_pdf = executor.execute(corrupt_pdf_code)
    assert r_pdf["ok"] is False
    assert r_pdf["status"] == "validation_failed"
    assert r_pdf["created_outputs"] == []
    assert not (desktop_dir / "bozuk.pdf").exists()

    # 2. returncode=0 ama boş (0 bayt) XLSX
    empty_xlsx_code = """
import os
from pathlib import Path
(Path(os.environ["IZ_TASK_DIR"]) / "bos.xlsx").write_bytes(b"")
"""
    r_empty = executor.execute(empty_xlsx_code, expected_type="xlsx")
    assert r_empty["ok"] is False
    assert r_empty["status"] == "validation_failed"
    assert r_empty["created_outputs"] == []

    # 3. İstenen Excel yerine ilgisiz metin dosyası üretildi -> reddedilmeli
    wrong_type_code = """
import os
from pathlib import Path
(Path(os.environ["IZ_TASK_DIR"]) / "alakasiz.txt").write_text("Sadece düz metin", encoding="utf-8")
"""
    r_wrong = executor.execute(wrong_type_code, expected_type="xlsx")
    assert r_wrong["ok"] is False
    assert r_wrong["status"] == "validation_failed"
    assert r_wrong["created_outputs"] == []
    assert list(export_dir.glob("*")) == []


def test_stage2b_validates_docx_and_csv_schemas(tmp_path: Path):
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")

    # Geçerli DOCX ve CSV (açık çıktı bildirimi ile)
    ok_code = """
import csv, os
from pathlib import Path
import docx

task_dir = Path(os.environ["IZ_TASK_DIR"])
doc = docx.Document()
doc.add_heading("Yönetici Özeti", level=1)
doc.add_paragraph("Proje kapsamı ve maliyet doğrulaması tamamlandı.")
doc.save(task_dir / "rapor.docx")

with open(task_dir / "veriler.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["Kalem", "Tutar"])
    w.writerow(["Sondaj", "15000"])
"""
    res = executor.execute(
        ok_code,
        expected_outputs=[
            {"path": "rapor.docx", "file_type": "docx", "required_sections": ["Yönetici Özeti"]},
            {"path": "veriler.csv", "file_type": "csv", "required_columns": ["Kalem", "Tutar"], "min_rows": 2},
        ],
    )
    assert res["ok"] is True
    assert res["status"] == "completed"
    assert len(res["created_outputs"]) == 2
    assert all(o["validation"]["valid"] for o in res["created_outputs"])

    # Eksik kolonlu CSV reddedilmeli
    bad_csv_code = """
import csv, os
from pathlib import Path
with open(Path(os.environ["IZ_TASK_DIR"]) / "veriler.csv", "w", encoding="utf-8-sig", newline="") as f:
    csv.writer(f).writerow(["YanlisKolon"])
"""
    res_bad = executor.execute(
        bad_csv_code,
        expected_outputs=[
            {"path": "veriler.csv", "file_type": "csv", "required_columns": ["Kalem", "Tutar"], "min_rows": 2}
        ],
    )
    assert res_bad["ok"] is False
    assert res_bad["status"] == "validation_failed"
    assert res_bad["created_outputs"] == []


def test_stage2b_ignores_unrelated_desktop_changes_during_execution(tmp_path: Path):
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    desktop_dir.mkdir(parents=True)

    # Görev dışında Masaüstünde duran ve görev sürerken başka bir uygulama tarafından değiştirilen dosya
    unrelated_xlsx = desktop_dir / "Harici_Baska_Uygulama.xlsx"
    wb_ext = openpyxl.Workbook()
    ws_ext = wb_ext.active
    ws_ext.append(["Konu", "Not"])
    ws_ext.append(["Özel Not", "Dokunulmamalı"])
    wb_ext.save(unrelated_xlsx)
    wb_ext.close()

    # Görev sırasında başka bir uygulama dosyayı değiştiriyor taklidi
    stop_flag = threading.Event()

    def touch_external_file():
        time.sleep(0.05)
        wb_m = openpyxl.load_workbook(unrelated_xlsx)
        wb_m.active.append(["Harici Güncelleme", "Değişti"])
        wb_m.save(unrelated_xlsx)
        wb_m.close()
        stop_flag.set()

    bg = threading.Thread(target=touch_external_file)
    bg.start()

    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")
    code = """
import os, time, openpyxl
from pathlib import Path

time.sleep(0.2)
wb = openpyxl.Workbook()
ws = wb.active
ws.append(["Kalem", "Tutar"])
ws.append(["Görev Çıktısı", 500])
wb.save(Path(os.environ["IZ_DESKTOP_DIR"]) / "Gorev_Ciktisi.xlsx")
"""
    res = executor.execute(code)
    bg.join(timeout=5)
    assert stop_flag.is_set()
    assert res["ok"] is True
    assert [o["file_name"] for o in res["created_outputs"]] == ["Gorev_Ciktisi.xlsx"]

    # Harici masaüstü dosyası ne çıktılara girmiş ne de otomatik biçimlendirilmiş olmalı
    wb_after = openpyxl.load_workbook(unrelated_xlsx)
    try:
        rgb = str(getattr(getattr(wb_after.active["A1"].fill, "fgColor", None), "rgb", "") or "")
        assert not rgb.endswith("1E4D40")
    finally:
        wb_after.close()


def test_stage2b_concurrent_tasks_never_cross_contaminate_outputs(tmp_path: Path):
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")

    results: dict[str, dict] = {}
    barrier = threading.Barrier(2)

    def run_worker(label: str, amount: int):
        barrier.wait(timeout=5)
        code = f"""
import os, time, openpyxl
from pathlib import Path
wb = openpyxl.Workbook()
ws = wb.active
ws.append(["Proje", "Tutar"])
ws.append(["{label}", {amount}])
time.sleep(0.1)
wb.save(Path(os.environ["IZ_DESKTOP_DIR"]) / "Ortak_Rapor.xlsx")
"""
        results[label] = executor.execute(code)

    t1 = threading.Thread(target=run_worker, args=("Proje_A", 1111))
    t2 = threading.Thread(target=run_worker, args=("Proje_B", 2222))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert results["Proje_A"]["ok"] is True
    assert results["Proje_B"]["ok"] is True
    out_a = results["Proje_A"]["created_outputs"][0]
    out_b = results["Proje_B"]["created_outputs"][0]
    assert out_a["task_id"] != out_b["task_id"]
    assert out_a["sha256"] != out_b["sha256"]
    assert out_a["desktop_path"] != out_b["desktop_path"]

    wb_a = openpyxl.load_workbook(out_a["file_path"])
    wb_b = openpyxl.load_workbook(out_b["file_path"])
    try:
        assert wb_a.active["A2"].value == "Proje_A"
        assert wb_a.active["B2"].value == 1111
        assert wb_b.active["A2"].value == "Proje_B"
        assert wb_b.active["B2"].value == 2222
    finally:
        wb_a.close()
        wb_b.close()


def test_stage2b_desktop_collision_preserves_existing_file(tmp_path: Path):
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    desktop_dir.mkdir(parents=True)

    existing_desktop = desktop_dir / "Maliyet.xlsx"
    existing_desktop.write_bytes(b"ORIJINAL_KULLANICI_DOSYASI")
    orig_sha = compute_file_sha256(existing_desktop)

    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")
    code = """
import os, openpyxl
from pathlib import Path
wb = openpyxl.Workbook()
ws = wb.active
ws.append(["Kalem", "Tutar"])
ws.append(["Yeni Veri", 900])
wb.save(Path(os.environ["IZ_DESKTOP_DIR"]) / "Maliyet.xlsx")
"""
    res = executor.execute(code)
    assert res["ok"] is True
    assert compute_file_sha256(existing_desktop) == orig_sha
    assert existing_desktop.read_bytes() == b"ORIJINAL_KULLANICI_DOSYASI"

    published_desktop = Path(res["created_outputs"][0]["desktop_path"])
    assert published_desktop.exists()
    assert published_desktop != existing_desktop
    assert published_desktop.name == "Maliyet_2.xlsx"


def test_stage2b_timeout_and_cancel_block_partial_outputs(tmp_path: Path):
    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    executor = PythonExecutorService(
        export_dir=export_dir,
        desktop_dir=desktop_dir,
        work_root=tmp_path / "py_runs",
        timeout_sec=0.35,
    )

    slow_code = """
import os, time
from pathlib import Path
(Path(os.environ["IZ_DESKTOP_DIR"]) / "yarim.pdf").write_bytes(b"%PDF-1.4\\nyarim")
time.sleep(5)
"""
    res_to = executor.execute(slow_code)
    assert res_to["ok"] is False
    assert res_to["status"] == "timed_out"
    assert res_to["created_outputs"] == []
    assert res_to["retry_blocked_on_partial"] is True
    assert not (desktop_dir / "yarim.pdf").exists()

    # İptal testi
    cancel_ev = threading.Event()
    executor_long = PythonExecutorService(
        export_dir=export_dir,
        desktop_dir=desktop_dir,
        work_root=tmp_path / "py_runs",
        timeout_sec=10.0,
    )
    threading.Timer(0.15, cancel_ev.set).start()
    res_cancel = executor_long.execute(slow_code, cancel_event=cancel_ev)
    assert res_cancel["ok"] is False
    assert res_cancel["status"] == "cancelled"
    assert res_cancel["created_outputs"] == []
    assert res_cancel["retry_blocked_on_partial"] is True


def test_stage2b_assistant_does_not_publish_rejected_or_failed_python_outputs(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    main_vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "b03_assistant.db")
    try:
        desktop_dir = tmp_path / "Desktop"
        main_vm.query_vm.assistant_service.pdf_export.desktop_dir = desktop_dir
        main_vm.query_vm.assistant_service.python_executor.desktop_dir = desktop_dir

        step = {"n": 0}

        def fake_stream(prompt, **kwargs):
            step["n"] += 1
            if step["n"] == 1:
                bad_code = (
                    "import os\n"
                    "from pathlib import Path\n"
                    "Path(os.environ['IZ_DESKTOP_DIR'], 'bozuk.pdf').write_bytes(b'%PDF-1.4\\nyarim')\n"
                    "raise RuntimeError('Bozuk PDF hatasi')\n"
                )
                yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": bad_code}})}
            else:
                assert "Yayımlanmayan dosyalar" in prompt or "başarısız oldu" in prompt
                yield {"type": "token", "delta": "PDF oluşturma sırasında Python hatası oluştu; dosya üretilemedi."}

        main_vm.engine.provider.stream_ollama_api = fake_stream
        events = list(
            main_vm.query_vm.assistant_service.stream_run(
                question="Lütfen bir PDF raporu oluştur",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=False,
            )
        )
        done = next(ev for ev in events if ev["type"] == "done")["payload"]
        assert done["file_exports"] == []
        assert done["pdf_export"] is None
        assert len(done["executed_scripts"]) == 1
        assert done["executed_scripts"][0]["ok"] is False
        assert done["executed_scripts"][0]["retry_blocked_on_partial"] is True
        assert not (desktop_dir / "bozuk.pdf").exists()
    finally:
        main_vm.close()


def test_stage2b_multiprocess_concurrent_20_iterations_same_filename_zero_collisions(tmp_path: Path):
    """Kabul Madde 1: 20 tekrarda bağımsız OS süreçleri aynı dosya adına eşzamanlı yazarken sıfır çakışma + SHA-256/hücre paritesi."""
    import os
    import subprocess
    import sys

    project_root = Path(__file__).resolve().parents[1]
    worker_code = """
import json, os, sys, time
from pathlib import Path
from services.python_executor_service import PythonExecutorService

export_dir = Path(sys.argv[1])
desktop_dir = Path(sys.argv[2])
work_root = Path(sys.argv[3])
go_file = Path(sys.argv[4])
ready_file = Path(sys.argv[5])
label = sys.argv[6]
amount = int(sys.argv[7])

ready_file.write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 15.0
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
"""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(project_root)

    seen_desktop_paths_total: list[str] = []
    for iteration in range(1, 21):
        iter_dir = tmp_path / f"iter_{iteration:02d}"
        export_dir = iter_dir / "exports"
        desktop_dir = iter_dir / "desktop"
        work_root = iter_dir / "py_runs"
        desktop_dir.mkdir(parents=True, exist_ok=True)

        existing_user_file = None
        existing_sha = None
        if iteration % 2 == 0:
            existing_user_file = desktop_dir / "Ortak_Rapor.xlsx"
            existing_user_file.write_bytes(f"KULLANICI_ORIJINAL_{iteration}".encode("utf-8"))
            existing_sha = compute_file_sha256(existing_user_file)

        go_file = iter_dir / "go.flag"
        ready_a = iter_dir / "ready_a.flag"
        ready_b = iter_dir / "ready_b.flag"
        label_a, amt_a = f"Proje_A_{iteration:02d}", 10000 + iteration * 111
        label_b, amt_b = f"Proje_B_{iteration:02d}", 20000 + iteration * 222

        p_a = subprocess.Popen(
            [sys.executable, "-c", worker_code, str(export_dir), str(desktop_dir), str(work_root), str(go_file), str(ready_a), label_a, str(amt_a)],
            cwd=str(project_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        p_b = subprocess.Popen(
            [sys.executable, "-c", worker_code, str(export_dir), str(desktop_dir), str(work_root), str(go_file), str(ready_b), label_b, str(amt_b)],
            cwd=str(project_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

        wait_dl = time.monotonic() + 15.0
        while (not ready_a.exists() or not ready_b.exists()) and time.monotonic() < wait_dl:
            time.sleep(0.005)
        go_file.write_text("go", encoding="utf-8")

        out_a_raw, err_a = p_a.communicate(timeout=30)
        out_b_raw, err_b = p_b.communicate(timeout=30)
        assert p_a.returncode == 0, err_a
        assert p_b.returncode == 0, err_b

        res_a = json.loads(out_a_raw.strip().splitlines()[-1])
        res_b = json.loads(out_b_raw.strip().splitlines()[-1])
        assert res_a["ok"] is True and res_b["ok"] is True

        info_a = res_a["created_outputs"][0]
        info_b = res_b["created_outputs"][0]
        d_a = Path(info_a["desktop_path"])
        d_b = Path(info_b["desktop_path"])
        assert d_a != d_b
        assert d_a.exists() and d_b.exists()
        assert compute_file_sha256(d_a) == info_a["sha256"]
        assert compute_file_sha256(d_b) == info_b["sha256"]
        assert info_a["sha256"] != info_b["sha256"]
        seen_desktop_paths_total.extend([str(d_a), str(d_b)])

        wb_a = openpyxl.load_workbook(d_a, data_only=True)
        wb_b = openpyxl.load_workbook(d_b, data_only=True)
        try:
            assert wb_a.active["A2"].value == label_a
            assert wb_a.active["B2"].value == amt_a
            assert wb_b.active["A2"].value == label_b
            assert wb_b.active["B2"].value == amt_b
        finally:
            wb_a.close()
            wb_b.close()

        if existing_user_file is not None:
            assert compute_file_sha256(existing_user_file) == existing_sha
            assert d_a.name != "Ortak_Rapor.xlsx" and d_b.name != "Ortak_Rapor.xlsx"

    assert len(seen_desktop_paths_total) == 40
    assert len(set(seen_desktop_paths_total)) == 40


def test_stage2b_interrupted_copy_cleans_up_and_publishes_no_download_url(tmp_path: Path, monkeypatch):
    """Kopyalama yarıda kesilirse geçici/kısmi çıktı temizlenmeli, mevcut kullanıcı dosyası korunmalı ve indirme bağlantısı sunulmamalı."""
    import shutil

    export_dir = tmp_path / "exports"
    desktop_dir = tmp_path / "desktop"
    desktop_dir.mkdir(parents=True, exist_ok=True)
    user_existing = desktop_dir / "Ortak_Rapor.xlsx"
    user_existing.write_bytes(b"MEVCUT_KULLANICI_DOSYASI")
    user_sha = compute_file_sha256(user_existing)

    executor = PythonExecutorService(export_dir=export_dir, desktop_dir=desktop_dir, work_root=tmp_path / "py_runs")
    real_copyfileobj = shutil.copyfileobj
    calls = {"n": 0}

    def failing_on_desktop_copy(fsrc, fdst, length=65536):
        calls["n"] += 1
        # 1. çağrı export_dir kopyası; 2. çağrı desktop_dir kopyası -> yarıda kes
        if calls["n"] >= 2:
            fdst.write(b"YARIM_BOZUK_BAYT")
            raise IOError("Simüle edilen disk kopyalama kesintisi")
        return real_copyfileobj(fsrc, fdst, length)

    monkeypatch.setattr(shutil, "copyfileobj", failing_on_desktop_copy)

    code = """
import os, openpyxl
from pathlib import Path
wb = openpyxl.Workbook()
ws = wb.active
ws.append(["Proje", "Tutar"])
ws.append(["Kesinti_Test", 7777])
wb.save(Path(os.environ["IZ_DESKTOP_DIR"]) / "Ortak_Rapor.xlsx")
"""
    res = executor.execute(code)
    assert res["ok"] is False
    assert res["status"] == "delivery_failed"
    assert res["created_outputs"] == []
    assert res["created_pdfs"] == []
    assert res["created_files"] == []

    # Export ve desktop dizininde yarım veya geçici dosya kalmamalı; kullanıcının mevcut dosyası korunmalı
    assert list(export_dir.glob("*")) == []
    remaining_desktop = sorted(p.name for p in desktop_dir.iterdir())
    assert remaining_desktop == ["Ortak_Rapor.xlsx"]
    assert compute_file_sha256(user_existing) == user_sha

