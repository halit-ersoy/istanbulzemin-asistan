"""İstanbulzemin AI — GitHub `-live-` Kontrollü Otomatik Güncelleme ve Geri Alma (Rollback) Aracı.

Özellikler:
- Uzak depo (`origin/<branch>`) üzerinde yalnızca commit mesajında `-live-` işareti bulunan
  en güncel commit'i hedef alır; `-live-` içermeyen geliştirme commit'lerini görmezden gelir.
- Güncelleme gerekirse önce çalışan sunucuya `/api/system/graceful-stop` ile güvenli durdurma
  sinyali gönderir; SQLite / Qdrant / arşiv işçisinin temiz kapanmasını bekler.
- İzlenen dosyalarda yerel değişiklik varsa güncellemeyi durdurur; `.venv/`, `work/`, `*.db`,
  `*.qdrant`, harici config ve log klasörlerine dokunmaz.
- `requirements-lock.txt` değiştiyse bağımlılıkları kurar, sözdizimi ve modül içe aktarma
  doğrulaması yapar, uygulamayı başlatır ve `/api/status` sağlık kontrolünü bekler.
- Herhangi bir aşama başarısız olursa otomatik olarak önceki commit'e geri döner (rollback)
  ve kırık commit SHA'sını `failed_live_sha` olarak işaretleyip döngüye girmesini engeller.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator, Optional
import urllib.error
import urllib.request

DEFAULT_MARKER = "-live-"
MAX_LOG_BYTES = 5 * 1024 * 1024
_STOP_EVENT = threading.Event()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_file(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class _FileLogger:
    def __init__(self, log_path: Optional[Path]) -> None:
        self.log_path = log_path

    def log(self, level: str, message: str) -> None:
        line = f"[{_utc_now_iso()}] [{level}] {message}"
        print(line, flush=True)
        if not self.log_path:
            return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if self.log_path.exists() and self.log_path.stat().st_size >= MAX_LOG_BYTES:
                rotated = self.log_path.with_suffix(self.log_path.suffix + ".1")
                if rotated.exists():
                    rotated.unlink()
                self.log_path.replace(rotated)
            with self.log_path.open("a", encoding="utf-8", errors="replace") as f:
                f.write(line + "\n")
        except Exception:
            pass


@contextmanager
def _single_instance_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+", encoding="utf-8")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError as exc:
                raise RuntimeError(f"Başka bir LiveUpdater örneği zaten çalışıyor ({lock_path}).") from exc
        else:
            import fcntl

            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError as exc:
                raise RuntimeError(f"Başka bir LiveUpdater örneği zaten çalışıyor ({lock_path}).") from exc

        fh.seek(0)
        fh.truncate()
        fh.write(f"pid={os.getpid()} started={_utc_now_iso()}\n")
        fh.flush()
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
        try:
            fh.close()
        except Exception:
            pass


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("LC_ALL", "C.UTF-8")
    return env


def run_git(repo_dir: Path, args: list[str], *, check: bool = True, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    git_bin = os.getenv("ISTANBULZEMIN_GIT_EXE", "").strip() or "git"
    proc = subprocess.run(
        [git_bin, "-C", str(repo_dir), *args],
        cwd=str(repo_dir),
        env=_git_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"git {' '.join(args)} hatası (kod={proc.returncode}): {err}")
    return proc


@dataclass(frozen=True)
class LiveCommit:
    sha: str
    subject: str
    body: str
    committed_at: str


def find_latest_live_commit(
    repo_dir: Path,
    remote_ref: str,
    marker: str = DEFAULT_MARKER,
    *,
    scan_limit: int = 300,
) -> Optional[LiveCommit]:
    """`remote_ref` geçmişinde mesajında `marker` geçen en güncel commit'i döner."""
    fmt = "%H%x1f%s%x1f%b%x1f%cI%x1e"
    for limit_args in ([f"-n", str(scan_limit)], []):
        proc = run_git(
            repo_dir,
            ["log", remote_ref, *limit_args, f"--format={fmt}"],
            check=True,
        )
        raw = proc.stdout or ""
        needle = marker.strip().lower()
        for rec in raw.split("\x1e"):
            rec = rec.strip("\r\n")
            if not rec:
                continue
            parts = rec.split("\x1f")
            if len(parts) < 4:
                continue
            sha, subject, body, committed_at = (
                parts[0].strip(),
                parts[1].strip(),
                parts[2].strip(),
                parts[3].strip(),
            )
            full_msg = f"{subject}\n{body}".lower()
            if needle in full_msg:
                return LiveCommit(sha=sha, subject=subject, body=body, committed_at=committed_at)
        if not limit_args:
            break
    return None


def _is_tracked_tree_dirty(repo_dir: Path) -> tuple[bool, str]:
    proc = run_git(repo_dir, ["status", "--porcelain", "--untracked-files=no"], check=True)
    out = (proc.stdout or "").strip()
    return bool(out), out


def _checkout_target_commit(repo_dir: Path, branch: str, target_sha: str) -> None:
    cur_branch = (run_git(repo_dir, ["rev-parse", "--abbrev-ref", "HEAD"], check=True).stdout or "").strip()
    is_anc = run_git(repo_dir, ["merge-base", "--is-ancestor", "HEAD", target_sha], check=False).returncode == 0
    if is_anc and cur_branch == branch:
        run_git(repo_dir, ["merge", "--ff-only", target_sha], check=True)
    else:
        run_git(repo_dir, ["checkout", "-B", branch, target_sha], check=True)


def _http_json_request(
    url: str,
    *,
    method: str = "GET",
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any]]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method=method)
    if method.upper() == "POST":
        req.add_header("Content-Type", "application/json")
        req.data = b"{}"
    with opener.open(req, timeout=timeout) as resp:
        status = int(getattr(resp, "status", 0) or 0)
        raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw) if raw.strip() else {}
        return status, parsed if isinstance(parsed, dict) else {}


def _find_repo_main_pids(repo_dir: Path) -> list[int]:
    resolved_repo = str(repo_dir.resolve()).lower()
    expected_main = str((repo_dir / "main.py").resolve()).lower()
    if os.name == "nt":
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name = 'python.exe'\" | "
            "Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return []
        try:
            items = json.loads(proc.stdout)
        except Exception:
            return []
        if isinstance(items, dict):
            items = [items]
        pids: list[int] = []
        for row in items:
            if not isinstance(row, dict):
                continue
            cmd = str(row.get("CommandLine") or "").lower()
            exe = str(row.get("ExecutablePath") or "").lower()
            pid = row.get("ProcessId")
            if not pid or int(pid) == os.getpid():
                continue
            is_main_arg = bool(re.search(r'(?i)(?:^|\s|")main\.py(?:\s|"|$)', cmd))
            if expected_main in cmd or ((resolved_repo in cmd or resolved_repo in exe) and is_main_arg):
                pids.append(int(pid))
        return pids
    return []


def _terminate_pid(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def default_stop_app(
    *,
    repo_dir: Path,
    stop_url: str,
    task_name: Optional[str],
    grace_timeout_seconds: float,
    logger: _FileLogger,
) -> bool:
    """Çalışan sunucuyu önce HTTP `/api/system/graceful-stop` ile zarifçe durdurur."""
    pids_before = _find_repo_main_pids(repo_dir)
    if not pids_before and not task_name:
        logger.log("INFO", "Çalışan main.py süreci bulunamadı; durdurma adımı atlanıyor.")
        return True

    graceful_accepted = False
    try:
        status, data = _http_json_request(stop_url, method="POST", timeout=5.0)
        graceful_accepted = 200 <= status < 300
        logger.log("INFO", f"Güvenli durdurma sinyali gönderildi (HTTP {status}, aktif iş: {data.get('active_work')}).")
    except urllib.error.HTTPError as exc:
        logger.log("WARN", f"HTTP güvenli durdurma isteği reddedildi (HTTP {exc.code}); görev/süreç durdurmaya geçiliyor.")
    except Exception as exc:
        logger.log("WARN", f"HTTP güvenli durdurma isteği gönderilemedi ({exc}); süreç/görev kontrolü yapılıyor.")

    wait_seconds = max(5.0, float(grace_timeout_seconds)) if graceful_accepted else 1.5
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        alive = _find_repo_main_pids(repo_dir)
        if not alive:
            if task_name and os.name == "nt":
                task_wait_until = time.monotonic() + 5.0
                while time.monotonic() < task_wait_until:
                    st_chk = subprocess.run(
                        [
                            "powershell",
                            "-NoProfile",
                            "-Command",
                            f"(Get-ScheduledTask -TaskName '{task_name}' -ErrorAction SilentlyContinue).State",
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=10,
                    )
                    state_txt = (st_chk.stdout or "").strip()
                    if state_txt != "Running":
                        break
                    time.sleep(0.4)
                else:
                    subprocess.run(
                        [
                            "powershell",
                            "-NoProfile",
                            "-Command",
                            f"Stop-ScheduledTask -TaskName '{task_name}' -ErrorAction SilentlyContinue",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    time.sleep(0.6)
            logger.log("INFO", "Uygulama süreci güvenli şekilde kapandı.")
            return True
        time.sleep(0.5 if not graceful_accepted else 1.0)

    if task_name and os.name == "nt":
        logger.log("WARN", f"Zamanlanmış görev durduruluyor: {task_name}")
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"Stop-ScheduledTask -TaskName '{task_name}' -ErrorAction SilentlyContinue"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        time.sleep(2.0)

    remaining = _find_repo_main_pids(repo_dir)
    if remaining:
        logger.log("WARN", f"Zaman aşımı sonrası kalan süreçler sonlandırılıyor: {remaining}")
        for pid in remaining:
            _terminate_pid(pid)
        term_deadline = time.monotonic() + 6.0
        while time.monotonic() < term_deadline:
            still_alive = _find_repo_main_pids(repo_dir)
            if not still_alive:
                return True
            for pid in still_alive:
                _terminate_pid(pid)
            time.sleep(0.5)
    return len(_find_repo_main_pids(repo_dir)) == 0


def default_start_app(
    *,
    repo_dir: Path,
    python_exe: Path,
    task_name: Optional[str],
    start_cmd: Optional[Path],
    port: int,
    logger: _FileLogger,
) -> bool:
    if task_name and os.name == "nt":
        chk = subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"(Get-ScheduledTask -TaskName '{task_name}' -ErrorAction SilentlyContinue) -ne $null"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        task_exists = chk.returncode == 0 and "true" in (chk.stdout or "").lower()
        if task_exists:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", f"Start-ScheduledTask -TaskName '{task_name}'"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            if proc.returncode != 0:
                logger.log("ERROR", f"Start-ScheduledTask başarısız ({task_name}): {proc.stderr.strip()}")
                return False
            logger.log("INFO", f"Zamanlanmış görev başlatıldı: {task_name}")
            return True
        if not start_cmd:
            logger.log("ERROR", f"Zamanlanmış görev bulunamadı ({task_name}) ve --start-cmd verilmedi.")
            return False
        logger.log("WARN", f"Zamanlanmış görev ({task_name}) kayıtlı değil; --start-cmd ile başlatılıyor.")

    if start_cmd and start_cmd.is_file():
        creation = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if os.name == "nt":
            subprocess.Popen(
                ["cmd.exe", "/c", str(start_cmd)],
                cwd=str(start_cmd.parent),
                creationflags=creation,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                [str(start_cmd)],
                cwd=str(start_cmd.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        logger.log("INFO", f"Başlatıcı betik çalıştırıldı: {start_cmd}")
        return True

    creation = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    bind_host = os.getenv("ISTANBULZEMIN_HOST", "").strip() or "0.0.0.0"
    subprocess.Popen(
        [str(python_exe), str(repo_dir / "main.py"), "--host", bind_host, "--port", str(port), "--no-browser"],
        cwd=str(repo_dir),
        creationflags=creation,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    logger.log("INFO", f"main.py doğrudan başlatıldı (host={bind_host}, port={port}).")
    return True


def default_wait_health(health_url: str, timeout_seconds: float, logger: _FileLogger) -> bool:
    deadline = time.monotonic() + max(5.0, float(timeout_seconds))
    while time.monotonic() < deadline:
        try:
            status, payload = _http_json_request(health_url, method="GET", timeout=3.0)
            if 200 <= status < 300 and isinstance(payload, dict):
                logger.log("INFO", f"Sağlık kontrolü geçti: {health_url} (profil={payload.get('profile_name')})")
                return True
        except Exception:
            pass
        time.sleep(1.5)
    logger.log("ERROR", f"Sağlık kontrolü {timeout_seconds:.0f}s içinde yanıt vermedi: {health_url}")
    return False


def _requirements_signature(repo_dir: Path) -> tuple[Optional[str], Optional[str]]:
    return (
        _sha256_file(repo_dir / "requirements-lock.txt"),
        _sha256_file(repo_dir / "requirements-voice.txt"),
    )


def default_install_deps(repo_dir: Path, python_exe: Path, logger: _FileLogger) -> None:
    req = repo_dir / "requirements-lock.txt"
    if req.is_file():
        logger.log("INFO", "requirements-lock.txt değişti; bağımlılıklar güncelleniyor...")
        proc = subprocess.run(
            [str(python_exe), "-m", "pip", "install", "-r", str(req)],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"pip install başarısız: {(proc.stderr or proc.stdout).strip()}")

    req_voice = repo_dir / "requirements-voice.txt"
    if req_voice.is_file():
        logger.log("INFO", "requirements-voice.txt bağımlılıkları kontrol ediliyor/güncelleniyor...")
        v_proc = subprocess.run(
            [str(python_exe), "-m", "pip", "install", "-r", str(req_voice)],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
        )
        if v_proc.returncode != 0:
            logger.log(
                "WARN",
                f"requirements-voice.txt kurulumu tamamlanamadı (ses ekranından tekrar denenebilir): {(v_proc.stderr or v_proc.stdout).strip()}",
            )

    chk = subprocess.run(
        [str(python_exe), "-m", "pip", "check"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if chk.returncode != 0:
        raise RuntimeError(f"pip check başarısız: {(chk.stderr or chk.stdout).strip()}")


def default_smoke_check(repo_dir: Path, python_exe: Path, logger: _FileLogger) -> None:
    targets = [p for p in ("main.py", "models", "services", "viewmodels", "views", "workers") if (repo_dir / p).exists()]
    if targets:
        proc = subprocess.run(
            [str(python_exe), "-m", "compileall", "-q", *targets],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"compileall sözdizimi hatası: {(proc.stderr or proc.stdout).strip()}")
    imp = subprocess.run(
        [str(python_exe), "-c", "import views.web_view, viewmodels.main_viewmodel, services.deep_index_service"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if imp.returncode != 0:
        raise RuntimeError(f"Modül içe aktarma doğrulaması başarısız: {(imp.stderr or imp.stdout).strip()}")
    logger.log("INFO", "Ön başlatma duman testi (compileall + import) geçti.")


def resolve_python_exe(repo_dir: Path, explicit: Optional[Path] = None) -> Path:
    if explicit:
        return explicit
    venv_win = repo_dir / ".venv" / "Scripts" / "python.exe"
    if venv_win.is_file():
        return venv_win
    venv_nix = repo_dir / ".venv" / "bin" / "python"
    if venv_nix.is_file():
        return venv_nix
    return Path(sys.executable)


def check_and_apply_live_update(
    *,
    repo_dir: Path,
    remote: str = "origin",
    branch: str = "main",
    marker: str = DEFAULT_MARKER,
    state_file: Path,
    log_file: Optional[Path] = None,
    python_exe: Optional[Path] = None,
    task_name: Optional[str] = None,
    start_cmd: Optional[Path] = None,
    port: int = 80,
    health_url: Optional[str] = None,
    stop_url: Optional[str] = None,
    grace_timeout_seconds: float = 120.0,
    health_timeout_seconds: float = 120.0,
    skip_deps: bool = False,
    dry_run: bool = False,
    stop_fn: Optional[Callable[[], bool]] = None,
    start_fn: Optional[Callable[[], bool]] = None,
    health_fn: Optional[Callable[[], bool]] = None,
    deps_fn: Optional[Callable[[], None]] = None,
    smoke_fn: Optional[Callable[[], None]] = None,
) -> dict[str, Any]:
    """GitHub'dan `-live-` işaretli son commit'i denetler ve gerekiyorsa güvenli güncelleme uygular."""
    repo_dir = repo_dir.resolve()
    py_exe = resolve_python_exe(repo_dir, python_exe)
    logger = _FileLogger(log_file)
    eff_health_url = health_url or f"http://127.0.0.1:{port}/api/status"
    eff_stop_url = stop_url or f"http://127.0.0.1:{port}/api/system/graceful-stop"

    state = _load_json_dict(state_file)
    history = list(state.get("history") or [])

    def _save_state(status: str, **extra: Any) -> dict[str, Any]:
        entry = {
            "at": _utc_now_iso(),
            "status": status,
            "target_sha": extra.get("target_sha"),
            "detail": extra.get("detail"),
        }
        next_history = (history + [entry])[-20:]
        new_state = {
            **state,
            **extra,
            "remote": remote,
            "branch": branch,
            "marker": marker,
            "last_checked_at": _utc_now_iso(),
            "last_status": status,
            "history": next_history,
        }
        if not dry_run:
            _atomic_write_json(state_file, new_state)
        return new_state

    # 1. Fetch
    run_git(repo_dir, ["fetch", remote, branch, "--prune"], check=True)
    remote_ref = f"{remote}/{branch}"
    head_sha = (run_git(repo_dir, ["rev-parse", "HEAD"], check=True).stdout or "").strip()

    live = find_latest_live_commit(repo_dir, remote_ref, marker=marker)
    if live is None:
        logger.log("INFO", f"{remote_ref} üzerinde '{marker}' işaretli commit bulunamadı.")
        return _save_state("no_live_commit", current_sha=head_sha, detail="live_commit_none")

    if live.sha == head_sha:
        return _save_state(
            "up_to_date",
            current_sha=head_sha,
            last_live_sha=live.sha,
            last_live_subject=live.subject,
            detail="already_on_latest_live",
        )

    if state.get("failed_live_sha") == live.sha:
        logger.log("WARN", f"Daha önce başarısız olup geri alınan commit atlanıyor: {live.sha[:8]} ({live.subject})")
        return _save_state(
            "skipped_failed_commit",
            current_sha=head_sha,
            target_sha=live.sha,
            detail="previously_failed_and_rolled_back",
        )

    dirty, dirty_detail = _is_tracked_tree_dirty(repo_dir)
    if dirty:
        logger.log("ERROR", f"İzlenen dosyalarda yerel değişiklik var; güncelleme iptal edildi:\n{dirty_detail}")
        return _save_state(
            "dirty_working_tree",
            current_sha=head_sha,
            target_sha=live.sha,
            detail=dirty_detail,
        )

    if dry_run:
        logger.log("INFO", f"[DRY-RUN] Yeni live sürüm algılandı: {head_sha[:8]} -> {live.sha[:8]} ({live.subject})")
        return {
            "status": "update_available",
            "dry_run": True,
            "current_sha": head_sha,
            "target_sha": live.sha,
            "target_subject": live.subject,
            "committed_at": live.committed_at,
        }

    logger.log("INFO", f"Yeni '{marker}' sürümü bulundu: {head_sha[:8]} -> {live.sha[:8]} | {live.subject}")

    do_stop = stop_fn or (
        lambda: default_stop_app(
            repo_dir=repo_dir,
            stop_url=eff_stop_url,
            task_name=task_name,
            grace_timeout_seconds=grace_timeout_seconds,
            logger=logger,
        )
    )
    do_start = start_fn or (
        lambda: default_start_app(
            repo_dir=repo_dir,
            python_exe=py_exe,
            task_name=task_name,
            start_cmd=start_cmd,
            port=port,
            logger=logger,
        )
    )
    do_health = health_fn or (lambda: default_wait_health(eff_health_url, health_timeout_seconds, logger))
    do_deps = deps_fn or (lambda: default_install_deps(repo_dir, py_exe, logger))
    do_smoke = smoke_fn or (lambda: default_smoke_check(repo_dir, py_exe, logger))

    prev_req_sig = _requirements_signature(repo_dir)

    if not do_stop():
        msg = "Çalışan uygulama güvenli şekilde durdurulamadı; güncelleme ertelendi."
        logger.log("ERROR", msg)
        return _save_state("stop_failed", current_sha=head_sha, target_sha=live.sha, detail=msg)

    try:
        _checkout_target_commit(repo_dir, branch, live.sha)
        new_req_sig = _requirements_signature(repo_dir)
        if (not skip_deps) and any(new_req_sig) and new_req_sig != prev_req_sig:
            do_deps()
        do_smoke()
        if not do_start():
            raise RuntimeError("Güncellenmiş uygulama başlatılamadı.")
        if not do_health():
            raise RuntimeError("Güncellenmiş uygulama sağlık kontrolünden geçemedi.")
    except Exception as exc:
        err_msg = str(exc)
        logger.log("ERROR", f"Güncelleme başarısız ({live.sha[:8]}): {err_msg}. Önceki sürüme ({head_sha[:8]}) geri dönülüyor...")
        try:
            do_stop()
        except Exception:
            pass
        run_git(repo_dir, ["checkout", "-B", branch, head_sha], check=True)
        restored_req_sig = _requirements_signature(repo_dir)
        if (not skip_deps) and any(prev_req_sig) and restored_req_sig == prev_req_sig:
            try:
                do_deps()
            except Exception as dep_exc:
                logger.log("WARN", f"Geri alma sonrası pip eşitleme uyarısı: {dep_exc}")
        restarted = False
        try:
            restarted = bool(do_start() and do_health())
        except Exception:
            restarted = False
        logger.log("WARN", f"Geri alma tamamlandı -> {head_sha[:8]} (sağlıklı_başlatma={restarted})")
        return _save_state(
            "rolled_back",
            current_sha=head_sha,
            target_sha=live.sha,
            failed_live_sha=live.sha,
            rollback_healthy=restarted,
            detail=err_msg,
        )

    logger.log("INFO", f"Güncelleme başarıyla tamamlandı: {live.sha[:8]} ({live.subject})")
    return _save_state(
        "updated",
        current_sha=live.sha,
        previous_sha=head_sha,
        last_live_sha=live.sha,
        last_live_subject=live.subject,
        last_updated_at=_utc_now_iso(),
        failed_live_sha=None,
        detail=live.subject,
    )


def _install_loop_signals() -> None:
    def _handle(sig_num: int, frame: Any) -> None:
        _ = (sig_num, frame)
        _STOP_EVENT.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle)
            except Exception:
                pass


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass

    default_repo = Path(__file__).resolve().parents[1]
    p = argparse.ArgumentParser(description="GitHub -live- Kontrollü Otomatik Güncelleyici")
    p.add_argument("--repo-dir", type=Path, default=default_repo)
    p.add_argument("--remote", type=str, default=os.getenv("ISTANBULZEMIN_LIVE_REMOTE", "origin"))
    p.add_argument("--branch", type=str, default=os.getenv("ISTANBULZEMIN_LIVE_BRANCH", "main"))
    p.add_argument("--marker", type=str, default=os.getenv("ISTANBULZEMIN_LIVE_MARKER", DEFAULT_MARKER))
    p.add_argument("--state-file", type=Path, default=default_repo / "work" / "live-state.json")
    p.add_argument("--log-file", type=Path, default=default_repo / "work" / "live-updater.log")
    p.add_argument("--lock-file", type=Path, default=None)
    p.add_argument("--python-exe", type=Path, default=None)
    p.add_argument("--task-name", type=str, default=os.getenv("ISTANBULZEMIN_TASK_NAME") or None)
    p.add_argument("--start-cmd", type=Path, default=None)
    p.add_argument("--port", type=int, default=int(os.getenv("ISTANBULZEMIN_PORT", "80")))
    p.add_argument("--poll-seconds", type=int, default=int(os.getenv("ISTANBULZEMIN_LIVE_POLL_SECONDS", "60")))
    p.add_argument("--grace-timeout-seconds", type=float, default=120.0)
    p.add_argument("--health-timeout-seconds", type=float, default=120.0)
    p.add_argument("--skip-deps", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--once", action="store_true")
    args = p.parse_args(argv)

    repo_dir = args.repo_dir.resolve()
    lock_file = args.lock_file or args.state_file.with_name("live-updater.lock")
    logger = _FileLogger(args.log_file)

    if args.dry_run:
        res = check_and_apply_live_update(
            repo_dir=repo_dir,
            remote=args.remote,
            branch=args.branch,
            marker=args.marker,
            state_file=args.state_file,
            log_file=args.log_file,
            python_exe=args.python_exe,
            task_name=args.task_name,
            start_cmd=args.start_cmd,
            port=args.port,
            grace_timeout_seconds=args.grace_timeout_seconds,
            health_timeout_seconds=args.health_timeout_seconds,
            skip_deps=args.skip_deps,
            dry_run=True,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    _install_loop_signals()
    with _single_instance_lock(lock_file):
        if args.once:
            res = check_and_apply_live_update(
                repo_dir=repo_dir,
                remote=args.remote,
                branch=args.branch,
                marker=args.marker,
                state_file=args.state_file,
                log_file=args.log_file,
                python_exe=args.python_exe,
                task_name=args.task_name,
                start_cmd=args.start_cmd,
                port=args.port,
                grace_timeout_seconds=args.grace_timeout_seconds,
                health_timeout_seconds=args.health_timeout_seconds,
                skip_deps=args.skip_deps,
                dry_run=False,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 1 if res.get("last_status") in {"rolled_back", "stop_failed", "dirty_working_tree"} else 0

        logger.log(
            "INFO",
            f"GitHub '{args.marker}' izleyicisi başlatıldı (remote={args.remote}/{args.branch}, aralık={args.poll_seconds}s).",
        )
        poll_sec = max(10, int(args.poll_seconds))
        while not _STOP_EVENT.is_set():
            try:
                check_and_apply_live_update(
                    repo_dir=repo_dir,
                    remote=args.remote,
                    branch=args.branch,
                    marker=args.marker,
                    state_file=args.state_file,
                    log_file=args.log_file,
                    python_exe=args.python_exe,
                    task_name=args.task_name,
                    start_cmd=args.start_cmd,
                    port=args.port,
                    grace_timeout_seconds=args.grace_timeout_seconds,
                    health_timeout_seconds=args.health_timeout_seconds,
                    skip_deps=args.skip_deps,
                    dry_run=False,
                )
            except Exception as exc:
                logger.log("ERROR", f"Denetim döngüsünde geçici hata (yeniden denenecek): {exc}")
            if _STOP_EVENT.wait(timeout=float(poll_sec)):
                break
        logger.log("INFO", "GitHub LiveUpdater güvenli şekilde kapatıldı.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
