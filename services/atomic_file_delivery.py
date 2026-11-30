"""İşletim sistemi düzeyinde atomik dosya adı ayırma ve doğrulanmış teslimat yardımcıları.

Özellikler:
- `os.open(..., os.O_CREAT | os.O_EXCL | os.O_WRONLY)` ile hedef dosya adını çekirdek düzeyinde atomik olarak ayırır.
- Kullanıcının önceden var olan dosyalarına kesinlikle dokunmaz / üzerine yazmaz.
- Kopyalamayı aynı dizindeki gizli geçici dosyaya yazar, `fsync()` yapar, boyut ve SHA-256 doğrular ve `os.replace()` ile kesinleştirir.
- Herhangi bir hata/kesinti durumunda yalnızca bu görevin ayırdığı geçici ve rezerve dosyaları temizler; eksik veya bozuk kopyayı asla bırakmaz.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any, Optional


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_reserve_destination(
    dest_dir: Path,
    desired_name: str,
    *,
    max_attempts: int = 10000,
) -> Path:
    """Hedef klasörde kullanılmayan bir dosya adını `O_CREAT | O_EXCL` ile atomik olarak ayırır."""
    dest_root = Path(dest_dir)
    dest_root.mkdir(parents=True, exist_ok=True)
    raw_name = Path(desired_name).name or "cikti.bin"
    stem = Path(raw_name).stem or "cikti"
    suffix = Path(raw_name).suffix

    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    for idx in range(1, max_attempts + 1):
        fname = f"{stem}{suffix}" if idx == 1 else f"{stem}_{idx}{suffix}"
        candidate = dest_root / fname
        try:
            fd = os.open(str(candidate), flags, 0o644)
        except FileExistsError:
            continue
        os.close(fd)
        return candidate.resolve()

    # Son çare: benzersiz rastgele ek
    fallback = dest_root / f"{stem}_{uuid.uuid4().hex[:10]}{suffix}"
    fd = os.open(str(fallback), flags, 0o644)
    os.close(fd)
    return fallback.resolve()


def atomic_verified_copy_to_reserved(
    src: Path,
    reserved_dest: Path,
    *,
    expected_sha256: Optional[str] = None,
    cleanup_reserved_on_error: bool = True,
) -> dict[str, Any]:
    """Önceden atomik olarak ayrılmış hedefe doğrulanmış geçici kopya + `os.replace` uygular."""
    src_path = Path(src).resolve()
    dest_path = Path(reserved_dest).resolve()
    if not src_path.exists() or not src_path.is_file():
        if cleanup_reserved_on_error:
            dest_path.unlink(missing_ok=True)
        raise FileNotFoundError(f"Kaynak dosya bulunamadı: {src_path}")

    src_size = src_path.stat().st_size
    if src_size <= 0:
        if cleanup_reserved_on_error:
            dest_path.unlink(missing_ok=True)
        raise ValueError(f"Kaynak dosya boş (0 bayt) olduğu için teslim edilemez: {src_path}")

    src_sha = expected_sha256 or _sha256_file(src_path)
    tmp_name = f".iz_tmp_{os.getpid()}_{threading.get_ident()}_{uuid.uuid4().hex[:8]}{dest_path.suffix}"
    tmp_path = (dest_path.parent / tmp_name).resolve()

    try:
        from typing import IO, cast
        with open(src_path, "rb") as rf, open(tmp_path, "wb") as wf:
            shutil.copyfileobj(rf, cast(IO[bytes], wf), length=65536)
            wf.flush()
            os.fsync(wf.fileno())

        tmp_size = tmp_path.stat().st_size if tmp_path.exists() else -1
        if tmp_size != src_size:
            raise IOError(
                f"Kopyalanan dosya boyutu kaynakla uyuşmuyor ({tmp_size} != {src_size}): {dest_path.name}"
            )
        tmp_sha = _sha256_file(tmp_path)
        if tmp_sha != src_sha:
            raise IOError(
                f"Kopyalanan dosya SHA-256 özeti kaynakla uyuşmuyor ({tmp_sha[:12]} != {src_sha[:12]})."
            )

        os.replace(str(tmp_path), str(dest_path))
        try:
            shutil.copystat(str(src_path), str(dest_path))
        except OSError:
            pass

        final_size = dest_path.stat().st_size if dest_path.exists() else -1
        final_sha = _sha256_file(dest_path) if dest_path.exists() else ""
        if final_size != src_size or final_sha != src_sha:
            raise IOError(f"Nihai teslim dosyası doğrulamadan geçemedi: {dest_path}")

        return {
            "path": str(dest_path),
            "size_bytes": final_size,
            "sha256": final_sha,
        }
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        if cleanup_reserved_on_error:
            try:
                dest_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def atomic_deliver_file(
    src: Path,
    dest_dir: Path,
    desired_name: str,
    *,
    expected_sha256: Optional[str] = None,
) -> tuple[Path, dict[str, Any]]:
    """Hedef adı işletim sistemi düzeyinde atomik ayırır, doğrulanmış biçimde kopyalar ve yolu döner."""
    reserved = atomic_reserve_destination(dest_dir, desired_name)
    meta = atomic_verified_copy_to_reserved(
        src,
        reserved,
        expected_sha256=expected_sha256,
        cleanup_reserved_on_error=True,
    )
    return reserved, meta
