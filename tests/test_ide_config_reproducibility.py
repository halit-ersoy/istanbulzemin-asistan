"""Taşınabilir IDE ayarlarının temiz kurulumda yeniden üretilebilirliği ve Docling izolasyon testleri."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

from scripts.configure_ide import (
    FORBIDDEN_SHARED_IDE_FILES,
    PORTABLE_IDE_FILES,
    apply_portable_ide_settings,
    verify_portable_ide_settings,
)
from services.docling_adapter import DoclingAdapter


def test_repo_portable_ide_settings_and_gitignore_rules() -> None:
    """Depo kökündeki IDE dosyalarının taşınabilir olduğunu, kişisel/makine dosyalarının ignore edildiğini doğrular."""
    root = Path(__file__).resolve().parent.parent
    report = verify_portable_ide_settings(root, check_git_ignore=True)
    assert report["ok"] is True, f"IDE doğrulama hatası: {report['errors']}"
    assert report["git_ignore_checked"] is True
    assert report["docling_isolated"] is True


def test_clean_checkout_ide_reproducibility_without_personal_files(tmp_path: Path) -> None:
    """Hiç `.idea/` veya `.iml` bulunmayan temiz bir checkout dizininde ayarların yeniden üretilebildiğini doğrular."""
    clean_root = tmp_path / "clean_checkout"
    (clean_root / "views").mkdir(parents=True)
    (clean_root / "tests").mkdir(parents=True)
    shutil.copy2(
        Path(__file__).resolve().parent.parent / "extraction-settings.json",
        clean_root / "extraction-settings.json",
    )

    written = apply_portable_ide_settings(clean_root)
    assert len(written) == len(PORTABLE_IDE_FILES)

    # Kişisel veri kaynağı ve makineye özgü SDK/çalışma dosyaları yaratılmamış olmalı
    for forbidden in FORBIDDEN_SHARED_IDE_FILES:
        assert not (clean_root / forbidden).exists()

    report = verify_portable_ide_settings(clean_root, check_git_ignore=False)
    assert report["ok"] is True, f"Temiz checkout IDE doğrulaması başarısız: {report['errors']}"


def test_docling_adapter_uses_isolated_interpreter_subprocess(tmp_path: Path, monkeypatch) -> None:
    """Docling bağımlılıklarının proje kaynağı yerine ayrı Docling yorumlayıcısında çalıştırıldığını doğrular."""
    monkeypatch.delenv("ISTANBULZEMIN_DOCLING_PYTHON", raising=False)
    adapter = DoclingAdapter()
    assert adapter.python_path is not None
    norm_py = str(adapter.python_path).replace("\\", "/")
    assert "work/phase012/docling-env" in norm_py

    fake_python = tmp_path / "docling-python.exe"
    fake_python.write_text("", encoding="utf-8")
    sample_pdf = tmp_path / "ornek.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4\n")

    captured: dict[str, list[str] | dict[str, str]] = {}

    def _fake_run_local_process(cmd_args: list[str], timeout: int = 300, env: dict[str, str] | None = None):
        _ = timeout
        captured["args"] = list(cmd_args)
        captured["env"] = dict(env or {})
        out_path = Path(cmd_args[3])
        out_path.write_text(json.dumps({"full_text": "Docling test metni", "pages": []}), encoding="utf-8")

        class _Res:
            returncode = 0
            stderr = ""

        return _Res()

    monkeypatch.setattr("services.local_process.run_local_process", _fake_run_local_process)
    isolated_adapter = DoclingAdapter(python_path=str(fake_python))
    out = isolated_adapter.convert(sample_pdf, needs_ocr=False, page_numbers=[1])
    assert out["full_text"] == "Docling test metni"
    recorded_args = captured["args"]
    assert isinstance(recorded_args, list)
    assert recorded_args[0] == str(fake_python)
    assert Path(recorded_args[1]).name == "docling_extract.py"
