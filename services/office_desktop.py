"""Shared Windows desktop-session configuration for Office workers."""

import os
import tempfile
from pathlib import Path


def office_desktop_user() -> str:
    if os.name != "nt":
        return ""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Istanbulzemin") as key:
            user, _ = winreg.QueryValueEx(key, "ExcelDesktopUser")
    except FileNotFoundError:
        return ""
    return str(user).strip()


def office_work_root(desktop_user: str) -> Path:
    root = (
        Path(os.environ["ProgramData"]) / "IstanbulzeminExcelJobs"
        if desktop_user else Path(tempfile.gettempdir())
    ).resolve()
    if not root.is_dir():
        raise RuntimeError("Office masaüstü işçisinin yerel çalışma dizini bulunamadı.")
    if os.name == "nt":
        from ctypes import windll

        if windll.kernel32.GetDriveTypeW(str(root.anchor)) != 3:  # DRIVE_FIXED
            raise RuntimeError("Office çalışma kopyası için Windows'ta yerel diskte bir geçici dizin gerekiyor.")
    return root
