"""Taşınabilir IntelliJ / PyCharm proje ayarlarını uygular ve doğrular."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET


SQL_DIALECTS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<project version="4">
  <component name="SqlDialectMappings">
    <file url="PROJECT" dialect="SQLite" />
  </component>
</project>
"""

MODULES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<project version="4">
  <component name="ProjectModuleManager">
    <modules>
      <module fileurl="file://$PROJECT_DIR$/istanbulzemin-asistan.iml" filepath="$PROJECT_DIR$/istanbulzemin-asistan.iml" />
    </modules>
  </component>
</project>
"""

PROJECT_DEFAULT_PROFILE_XML = """<component name="InspectionProjectProfileManager">
  <profile version="1.0">
    <option name="myName" value="Project Default" />
    <inspection_tool class="JvmTaintAnalysis" enabled="true" level="WARNING" enabled_by_default="true" />
  </profile>
</component>
"""

PORTABLE_IML_XML = """<?xml version="1.0" encoding="UTF-8"?>
<module type="PYTHON_MODULE" version="4">
  <component name="NewModuleRootManager" inherit-compiler-output="true">
    <exclude-output />
    <content url="file://$MODULE_DIR$">
      <sourceFolder url="file://$MODULE_DIR$/views" type="java-resource" />
      <sourceFolder url="file://$MODULE_DIR$/tests" isTestSource="true" />
      <excludeFolder url="file://$MODULE_DIR$/.venv" />
      <excludeFolder url="file://$MODULE_DIR$/.pytest_cache" />
      <excludeFolder url="file://$MODULE_DIR$/exports" />
      <excludeFolder url="file://$MODULE_DIR$/istanbulzemin_archive.qdrant" />
      <excludeFolder url="file://$MODULE_DIR$/out" />
      <excludeFolder url="file://$MODULE_DIR$/py_runs" />
      <excludeFolder url="file://$MODULE_DIR$/work" />
    </content>
    <orderEntry type="inheritedJdk" />
    <orderEntry type="sourceFolder" forTests="false" />
  </component>
</module>
"""

PORTABLE_IDE_FILES: tuple[str, ...] = (
    ".idea/sqldialects.xml",
    ".idea/modules.xml",
    ".idea/inspectionProfiles/Project_Default.xml",
    "istanbulzemin-asistan.iml",
)

FORBIDDEN_SHARED_IDE_FILES: tuple[str, ...] = (
    ".idea/dataSources.xml",
    ".idea/dataSources.local.xml",
    ".idea/misc.xml",
    ".idea/workspace.xml",
)


def apply_portable_ide_settings(root: Path) -> list[Path]:
    """Temiz kurulum veya çalışma ağacı için taşınabilir IDE ayarlarını yazar.

    Kişisel veri kaynağı (`dataSources*.xml`) veya makineye özgü SDK (`misc.xml`) oluşturmaz.
    """
    written: list[Path] = []
    targets = {
        root / ".idea" / "sqldialects.xml": SQL_DIALECTS_XML,
        root / ".idea" / "modules.xml": MODULES_XML,
        root / ".idea" / "inspectionProfiles" / "Project_Default.xml": PROJECT_DEFAULT_PROFILE_XML,
        root / "istanbulzemin-asistan.iml": PORTABLE_IML_XML,
    }
    for path, content in targets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(path)
    return written


def verify_portable_ide_settings(root: Path, *, check_git_ignore: bool = True) -> dict[str, object]:
    """Taşınabilir IDE ayarlarını, kaynak/test kapsamını ve Docling izolasyonunu doğrular."""
    errors: list[str] = []

    for rel in PORTABLE_IDE_FILES:
        if not (root / rel).is_file():
            errors.append(f"Eksik taşınabilir IDE dosyası: {rel}")

    sql_path = root / ".idea" / "sqldialects.xml"
    if sql_path.is_file():
        sql_tree = ET.parse(sql_path)
        mappings = [
            (elem.attrib.get("url"), elem.attrib.get("dialect"))
            for elem in sql_tree.findall(".//component[@name='SqlDialectMappings']/file")
        ]
        if ("PROJECT", "SQLite") not in mappings:
            errors.append(f"SQLite proje lehçesi bulunamadı: {mappings}")

    mod_path = root / ".idea" / "modules.xml"
    if mod_path.is_file():
        mod_text = mod_path.read_text(encoding="utf-8")
        if "istanbulzemin-asistan.iml" not in mod_text:
            errors.append(".idea/modules.xml içinde istanbulzemin-asistan.iml tanımı yok")

    iml_path = root / "istanbulzemin-asistan.iml"
    iml_summary: dict[str, object] = {}
    if iml_path.is_file():
        iml_raw = iml_path.read_text(encoding="utf-8")
        if "docling-env" in iml_raw or "site-packages" in iml_raw:
            errors.append("istanbulzemin-asistan.iml içinde izole site-packages/docling-env proje kaynağı olmamalı")
        if "~\\IdeaProjects" in iml_raw or "~/IdeaProjects" in iml_raw:
            errors.append("istanbulzemin-asistan.iml içinde makineye özgü SDK/dizin yolu olmamalı")

        iml_tree = ET.parse(iml_path)
        source_folders = [
            (e.attrib.get("url", ""), e.attrib.get("type", ""), e.attrib.get("isTestSource", ""))
            for e in iml_tree.findall(".//content/sourceFolder")
        ]
        excludes = [e.attrib.get("url", "") for e in iml_tree.findall(".//content/excludeFolder")]
        order_entries = [dict(e.attrib) for e in iml_tree.findall(".//component[@name='NewModuleRootManager']/orderEntry")]

        if ("file://$MODULE_DIR$/views", "java-resource", "") not in source_folders:
            errors.append("views kaynak kökü (java-resource) tanımlı değil")
        if ("file://$MODULE_DIR$/tests", "", "true") not in source_folders:
            errors.append("tests dizini isTestSource='true' olarak tanımlı değil")
        for req_excl in (
            "file://$MODULE_DIR$/.venv",
            "file://$MODULE_DIR$/work",
            "file://$MODULE_DIR$/exports",
            "file://$MODULE_DIR$/py_runs",
            "file://$MODULE_DIR$/istanbulzemin_archive.qdrant",
        ):
            if req_excl not in excludes:
                errors.append(f"Hariç tutulmayan çalışma dizini: {req_excl}")
        if not any(oe.get("type") == "inheritedJdk" for oe in order_entries):
            errors.append("Taşınabilir <orderEntry type='inheritedJdk' /> eksik")
        if any(oe.get("jdkName") for oe in order_entries):
            errors.append("Makineye özgü jdkName paylaşılmamalı")

        iml_summary = {
            "source_folders": source_folders,
            "excludes": excludes,
            "order_entries": order_entries,
        }

    git_ignore_checked = False
    if check_git_ignore and (root / ".git").exists():
        git_ignore_checked = True
        for rel in PORTABLE_IDE_FILES:
            proc = subprocess.run(
                ["git", "check-ignore", "-q", rel],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                errors.append(f"Taşınabilir IDE dosyası .gitignore tarafından yoksayılıyor: {rel}")
        for rel in FORBIDDEN_SHARED_IDE_FILES:
            proc = subprocess.run(
                ["git", "check-ignore", "-q", rel],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"Kişisel/makineye özgü IDE dosyası .gitignore ile korunmuyor: {rel}")

    ext_cfg = root / "extraction-settings.json"
    docling_role_ok = False
    if ext_cfg.is_file():
        try:
            cfg_data = json.loads(ext_cfg.read_text(encoding="utf-8-sig"))
            docling_py = str(cfg_data.get("docling_python") or "")
            docling_role_ok = "work/phase012/docling-env" in docling_py.replace("\\", "/")
            if not docling_role_ok:
                errors.append(f"Beklenmeyen docling_python ayarı: {docling_py}")
        except Exception as exc:
            errors.append(f"extraction-settings.json okunamadı: {exc}")

    return {
        "ok": not errors,
        "root": str(root),
        "errors": errors,
        "iml": iml_summary,
        "git_ignore_checked": git_ignore_checked,
        "docling_isolated": docling_role_ok,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Taşınabilir IDE ayarlarını uygula/doğrula.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="Proje kök dizini")
    parser.add_argument("--apply", action="store_true", help="Taşınabilir .idea ve .iml dosyalarını yaz")
    parser.add_argument("--verify", action="store_true", help="Taşınabilir IDE ve Docling izolasyonunu doğrula")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if args.apply:
        apply_portable_ide_settings(root)
    if args.verify or not args.apply:
        report = verify_portable_ide_settings(root)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
