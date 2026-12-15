"""Export an existing, verified DOCX with Word's PDF renderer."""

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

from services.atomic_file_delivery import atomic_deliver_file
from services.office_desktop import office_desktop_user, office_work_root
from services.output_validator import compute_file_sha256, validate_output_file


def _check_docx_links(path: Path) -> None:
    with ZipFile(path) as package:
        for name in package.namelist():
            if name.lower().endswith("vbaproject.bin"):
                raise ValueError("Makro içeren Word dosyası PDF’ye dönüştürülemedi.")
            if not name.endswith(".rels"):
                continue
            root = etree.fromstring(package.read(name), etree.XMLParser(resolve_entities=False, no_network=True))
            if any(
                rel.get("TargetMode", "").lower() == "external"
                and not rel.get("Type", "").endswith("/hyperlink")
                for rel in root
            ):
                raise ValueError("Word dosyası dış şablona veya dış içeriğe bağlı. PDF dönüşümü tamamlanamadı.")


def convert_verified_word_export(export: dict, export_dir: Path) -> dict:
    if os.name != "nt":
        raise RuntimeError("DOCX → PDF dönüşümü için Windows üzerinde Microsoft Word gerekiyor.")
    export_dir = Path(export_dir).resolve()
    source_name = str(export.get("export_id") or export.get("relative_path") or "")
    source = (export_dir / source_name).resolve()
    if source.parent != export_dir or source.suffix.lower() != ".docx" or not source.is_file():
        raise ValueError("Sohbetteki Word çıktısı artık indirilebilir değil.")
    expected_sha = str(export.get("sha256") or "")
    if not expected_sha:
        raise ValueError("Word çıktısının doğrulama özeti bulunamadı.")
    desktop_user = office_desktop_user()
    worker = Path(__file__).with_name("word_pdf_worker.ps1")
    with tempfile.TemporaryDirectory(prefix="iz_word_pdf_", dir=office_work_root(desktop_user)) as directory:
        work = Path(directory)
        staged, pdf = work / "source.docx", work / "output.pdf"
        request, response = work / "request.json", work / "response.json"
        shutil.copyfile(source, staged)
        if compute_file_sha256(staged) != expected_sha:
            raise ValueError("Word çıktısının doğrulama özeti değişmiş.")
        _check_docx_links(staged)
        request.write_text(json.dumps({"source_path": str(staged), "output_path": str(pdf)}), encoding="utf-8")
        script = worker.with_name("workbook_desktop_launcher.ps1") if desktop_user else worker
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
               "-RequestPath", str(request), "-ResponsePath", str(response)]
        if desktop_user:
            cmd.extend(["-WorkerPath", str(worker), "-DesktopUser", desktop_user, "-TimeoutSeconds", "80"])
        try:
            subprocess.run(cmd, capture_output=True, timeout=90, check=False)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Word PDF dönüşümü zaman aşımına uğradı.") from exc
        if not response.is_file():
            raise RuntimeError("Word PDF işçisi sonuç vermedi.")
        result = json.loads(response.read_text(encoding="utf-8"))
        if not result.get("ok"):
            if result.get("error_kind") == "desktop_worker":
                raise RuntimeError("Office masaüstü işçisi çalışmadı. Yapılandırılan Windows oturumunu kontrol edin.")
            raise RuntimeError("Microsoft Word dosyayı açamadı veya PDF olarak dışa aktaramadı.")
        checked = validate_output_file(pdf, expected_type="pdf")
        if not checked.get("valid") or compute_file_sha256(source) != expected_sha:
            raise ValueError("PDF çıktısı veya kaynak Word dosyası doğrulamadan geçemedi.")
        display_name = Path(str(export.get("file_name") or source.name)).stem + ".pdf"
        path, meta = atomic_deliver_file(pdf, export_dir, f"word_{uuid.uuid4().hex}.pdf", expected_sha256=checked["sha256"])
    return {
        "export_id": path.name, "file_name": display_name, "file_path": str(path), "relative_path": path.name,
        "extension": ".pdf", "size_bytes": meta["size_bytes"], "sha256": meta["sha256"],
        "download_url": f"/api/export/file/{path.name}", "source_export_id": source_name,
        "source_sha256": expected_sha, "validation": {"valid": True},
    }
