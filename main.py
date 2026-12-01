"""İstanbulzemin AI — Tek Komutla Çalışan Web ve API Başlatıcısı (Faz 9)."""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Optional
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

ROOT_DIR = Path(__file__).resolve().parent


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass


def _venv_python_path() -> Path:
    if os.name == "nt":
        return ROOT_DIR / ".venv" / "Scripts" / "python.exe"
    return ROOT_DIR / ".venv" / "bin" / "python"


def _maybe_reexec_in_venv() -> None:
    """Sistem Python'u ile çalıştırıldıysa otomatik olarak proje .venv Python'una geçer."""
    if os.getenv("ISTANBULZEMIN_SKIP_VENV_REEXEC") == "1":
        return
    venv_py = _venv_python_path()
    if not venv_py.exists():
        return
    try:
        current_py = Path(sys.executable).resolve()
        target_py = venv_py.resolve()
    except Exception:
        return
    if current_py == target_py:
        return
    if sys.prefix != sys.base_prefix and Path(sys.prefix).resolve() == (ROOT_DIR / ".venv").resolve():
        return
    env = os.environ.copy()
    env["ISTANBULZEMIN_SKIP_VENV_REEXEC"] = "1"
    raise SystemExit(subprocess.call([str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]], cwd=str(ROOT_DIR), env=env))


def _http_get_ok(url: str, timeout: float = 1.5, contains_text: Optional[str] = None) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 0) or 0)
            if not (200 <= status < 300):
                return False
            if contains_text:
                body = resp.read(32768).decode("utf-8", errors="ignore").lower()
                return contains_text.lower() in body
            return True
    except Exception:
        return False


def _is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    probe_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    try:
        with socket.create_connection((probe_host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _detect_lan_ipv4() -> Optional[str]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith("127.") and ":" not in ip:
                return ip
    except OSError:
        pass
    return None


def _ensure_local_ollama(timeout_sec: float = 15.0) -> Optional[subprocess.Popen[Any]]:
    """Yerel taşınabilir Ollama sunucusu kapalıysa otomatik olarak başlatır."""
    if os.getenv("ISTANBULZEMIN_AUTO_START_OLLAMA", "1") == "0":
        return None

    base_url = os.getenv("ISTANBULZEMIN_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    parsed = urllib.parse.urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 11434

    if host not in {"127.0.0.1", "localhost", "::1"}:
        return None

    version_url = f"{base_url}/api/version"
    if _http_get_ok(version_url, timeout=1.5):
        print(f"Yerel Ollama servisi zaten çalışıyor: {base_url}")
        return None

    ollama_exe = ROOT_DIR / "work" / "phase3" / "ollama" / ("ollama.exe" if os.name == "nt" else "ollama")
    if not ollama_exe.exists():
        env_ollama = os.getenv("ISTANBULZEMIN_OLLAMA_EXE", "").strip()
        if env_ollama and Path(env_ollama).is_file():
            ollama_exe = Path(env_ollama)
        else:
            import shutil

            found_ollama = shutil.which("ollama")
            if found_ollama:
                ollama_exe = Path(found_ollama)
    if not ollama_exe.exists():
        print(f"Uyarı: Yerel Ollama yürütücüsü bulunamadı ({ollama_exe}); mevcut ortamla devam ediliyor.")
        return None

    from models.settings_model import resolve_ollama_models_dir

    phase3_dir = ROOT_DIR / "work" / "phase3"
    phase3_dir.mkdir(parents=True, exist_ok=True)
    models_dir = resolve_ollama_models_dir()
    stdout_path = phase3_dir / "ollama-stdout.log"
    stderr_path = phase3_dir / "ollama-stderr.log"
    pid_path = phase3_dir / "ollama.pid"

    env = os.environ.copy()
    env.setdefault("OLLAMA_HOST", f"{host}:{port}")
    env.setdefault("OLLAMA_NO_CLOUD", "1")
    env.setdefault("OLLAMA_MODELS", str(models_dir))
    env.setdefault("OLLAMA_NUM_PARALLEL", "1")
    env.setdefault("OLLAMA_MAX_LOADED_MODELS", "1")
    env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
    env.setdefault("OLLAMA_KV_CACHE_TYPE", "q4_0")

    print(f"Yerel Ollama servisi başlatılıyor: {base_url} ...")
    stdout_f = open(stdout_path, "ab")
    stderr_f = open(stderr_path, "ab")
    try:
        proc = subprocess.Popen(
            [str(ollama_exe), "serve"],
            cwd=str(ROOT_DIR),
            env=env,
            stdout=stdout_f,
            stderr=stderr_f,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    finally:
        stdout_f.close()
        stderr_f.close()

    try:
        pid_path.write_text(str(proc.pid), encoding="utf-8")
    except Exception:
        pass

    deadline = time.monotonic() + max(2.0, timeout_sec)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            print(f"Uyarı: Yerel Ollama erken kapandı (kod={proc.returncode}). Log: {stderr_path}")
            return None
        if _http_get_ok(version_url, timeout=1.0):
            print(f"Yerel Ollama hazır (PID {proc.pid}): {base_url}")
            return proc
        time.sleep(0.35)

    print(f"Uyarı: Yerel Ollama {timeout_sec:.0f}s içinde yanıt vermedi; sunucu başlatılmaya devam ediyor.")
    return proc


def _stop_spawned_ollama(proc: Optional[subprocess.Popen[Any]]) -> None:
    if proc is None or os.getenv("ISTANBULZEMIN_KEEP_OLLAMA_ON_EXIT", "0") == "1":
        return
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _open_browser_when_ready(url: str, timeout_sec: float = 180.0) -> None:
    def _worker() -> None:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if _http_get_ok(url, timeout=1.5):
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
                return
            time.sleep(0.4)

    t = threading.Thread(target=_worker, name="istanbulzemin-browser-open", daemon=True)
    t.start()


def build_app(
    *,
    start_watcher: bool = False,
    validate_roots: Optional[bool] = None,
) -> tuple[Any, Any]:
    from models.settings_model import archive_roots, resolve_runtime_profile
    from viewmodels.main_viewmodel import MainViewModel
    from views.web_view import create_app

    active_profile = resolve_runtime_profile()
    db_path = Path(active_profile["db_path"])
    should_validate = (
        bool(validate_roots)
        if validate_roots is not None
        else (os.getenv("ISTANBULZEMIN_VALIDATE_ROOT_ISOLATION", "0") == "1" or not os.getenv("PYTEST_CURRENT_TEST"))
    )
    allowed_roots = archive_roots(validate_isolation=should_validate)

    vm = MainViewModel(
        allowed_roots=allowed_roots,
        db_path=db_path,
        qdrant_path=active_profile["qdrant_path"],
        collection_name=active_profile["collection_name"],
        embedding_model=active_profile["embedding_model"],
        profile_name=active_profile["profile_name"],
        allow_cloud_for_internal=os.getenv("ISTANBULZEMIN_ALLOW_CLOUD", "1") == "1",
        allow_cloud_for_confidential=os.getenv("ISTANBULZEMIN_ALLOW_CLOUD_CONFIDENTIAL", "1") == "1",
        allow_unrestricted_paths=os.getenv("ISTANBULZEMIN_UNRESTRICTED_PATHS", "1") == "1",
    )
    if start_watcher:
        vm.start_archive_automation(run_startup_reconcile=True)
    return vm, create_app(vm)


def main(argv: Optional[list[str]] = None) -> int:
    _configure_stdio()
    _maybe_reexec_in_venv()

    parser = argparse.ArgumentParser(description="İstanbulzemin AI Web Paneli Başlatıcısı")
    parser.add_argument("--host", default=os.getenv("ISTANBULZEMIN_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("ISTANBULZEMIN_PORT", "8000")))
    parser.add_argument("--no-browser", action="store_true", help="Tarayıcıyı otomatik açma")
    parser.add_argument("--no-ollama", action="store_true", help="Yerel Ollama'yı otomatik başlatma")
    parser.add_argument("--no-watcher", action="store_true", help="Arşiv dosya izleyicisini başlatma")
    args = parser.parse_args(argv)

    browser_host = "127.0.0.1" if args.host in {"0.0.0.0", "::", ""} else args.host
    app_url = f"http://{browser_host}:{args.port}"
    open_browser = (not args.no_browser) and (os.getenv("ISTANBULZEMIN_NO_BROWSER", "0") != "1")

    if _is_port_open(args.host, args.port):
        if _http_get_ok(app_url, timeout=3.0, contains_text="stanbulzemin"):
            print(f"İstanbulzemin AI zaten çalışıyor: {app_url}")
            if open_browser:
                try:
                    webbrowser.open(app_url)
                except Exception:
                    pass
            return 0
        print(
            f"Hata: {args.host}:{args.port} portu başka bir süreç tarafından kullanılıyor. "
            f"Farklı bir port için `--port 8001` kullanabilirsiniz.",
            file=sys.stderr,
        )
        return 1

    if args.no_ollama:
        os.environ["ISTANBULZEMIN_AUTO_START_OLLAMA"] = "0"

    ollama_proc: Optional[subprocess.Popen[Any]] = None
    vm: Any = None
    shutdown_state: dict[str, Any] = {"count": 0, "server": None, "closing": False}
    tracked_signals: list[int] = [signal.SIGINT]
    if hasattr(signal, "SIGTERM"):
        tracked_signals.append(signal.SIGTERM)
    if hasattr(signal, "SIGBREAK"):
        tracked_signals.append(signal.SIGBREAK)
    prev_handlers: dict[int, Any] = {}

    def _iso_ts() -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def _sig_label(sig_num: int) -> str:
        try:
            return signal.Signals(sig_num).name
        except Exception:
            return f"SIG_{sig_num}"

    def _shielded_signal_handler(sig_num: int, frame: Any) -> None:
        _ = frame
        shutdown_state["count"] = int(shutdown_state["count"]) + 1
        cnt = int(shutdown_state["count"])
        sig_name = _sig_label(sig_num)
        watcher = getattr(getattr(vm, "archive_ops_vm", None), "watcher", None) if vm is not None else None
        active_desc = "başlatılıyor"
        if watcher is not None:
            try:
                watcher.request_stop()
                active_desc = watcher.describe_active_work()
            except Exception:
                active_desc = "durum okunamadı"
        srv = shutdown_state.get("server")
        if srv is not None:
            srv.should_exit = True
            srv.force_exit = False
        if cnt == 1:
            print(
                f"[{_iso_ts()}] Kapatma sinyali (#1, {sig_name}) alındı; yeni iş kabulü durduruluyor, "
                f"etkin yazıcı bekleniyor ({active_desc})...",
                flush=True,
            )
        else:
            print(
                f"[{_iso_ts()}] İkinci kapatma sinyali (#{cnt}, {sig_name}) alındı; "
                f"aktif yazıcı güvenli çıkışını tamamlarken zorla kesme uygulanmıyor ({active_desc}).",
                flush=True,
            )

    def _install_shield_handlers() -> None:
        for s in tracked_signals:
            try:
                signal.signal(s, _shielded_signal_handler)
            except Exception:
                pass

    try:
        for s in tracked_signals:
            try:
                prev_handlers[s] = signal.getsignal(s)
            except Exception:
                pass
        _install_shield_handlers()

        if str(args.host).strip().lower() not in {"127.0.0.1", "localhost", "::1", ""}:
            os.environ["ISTANBULZEMIN_BIND_HOST"] = str(args.host).strip()
            os.environ.setdefault("ISTANBULZEMIN_ALLOW_LAN", "1")

        ollama_proc = _ensure_local_ollama()
        print("Arşiv kataloğu ve vektör indeksi yükleniyor (ilk açılış ~25-40 sn sürebilir)...")
        watch_flag = (not args.no_watcher) and (os.getenv("ISTANBULZEMIN_NO_WATCHER", "0") != "1")
        vm, fastapi_app = build_app(start_watcher=watch_flag, validate_roots=True)
        import uvicorn

        config = uvicorn.Config(fastapi_app, host=args.host, port=args.port)
        server = uvicorn.Server(config)
        shutdown_state["server"] = server

        def _request_uvicorn_exit() -> None:
            watcher = getattr(getattr(vm, "archive_ops_vm", None), "watcher", None) if vm is not None else None
            if watcher is not None:
                try:
                    watcher.request_stop()
                except Exception:
                    pass
            srv = shutdown_state.get("server")
            if srv is not None:
                srv.should_exit = True
                srv.force_exit = False

        fastapi_app.state.shutdown_hook = _request_uvicorn_exit
        _install_shield_handlers()

        import contextlib

        @contextlib.contextmanager
        def _shielded_capture_signals():
            _install_shield_handlers()
            try:
                yield
            finally:
                _install_shield_handlers()

        server.capture_signals = _shielded_capture_signals  # type: ignore[method-assign]
        server.handle_exit = _shielded_signal_handler  # type: ignore[method-assign]

        print(f"İstanbulzemin AI Sistem Yönetim Merkezi başlatılıyor: {app_url}")
        if str(args.host).strip() in {"0.0.0.0", "::"}:
            lan_ip = _detect_lan_ipv4()
            if lan_ip:
                print(f"Ağ üzerinden erişim (LAN): http://{lan_ip}:{args.port} (dinlenen: {args.host}:{args.port})")
            else:
                print(f"Ağ üzerinden erişim aktif (dinlenen: {args.host}:{args.port})")
        print("Kapatmak için bu pencerede Ctrl+C tuşlarına basın.")
        if open_browser:
            _open_browser_when_ready(app_url)
        server.run()
        return 0
    finally:
        shutdown_state["closing"] = True
        _install_shield_handlers()
        try:
            if vm is not None:
                print(
                    f"[{_iso_ts()}] Sunucu kapanış temizliği başlatıldı (aktif yazıcı ve kilidin serbest bırakılması bekleniyor)...",
                    flush=True,
                )
                try:
                    vm.close()
                except Exception as exc:
                    print(f"[{_iso_ts()}] Uyarı: Kapanış temizliği sırasında hata: {exc}", file=sys.stderr, flush=True)
                else:
                    print(f"[{_iso_ts()}] Güvenli kapanış tamamlandı; katalog ve yazıcı kilidi temiz bırakıldı.", flush=True)
            _stop_spawned_ollama(ollama_proc)
        finally:
            for s, handler in prev_handlers.items():
                try:
                    if handler is not None:
                        signal.signal(s, handler)
                except Exception:
                    pass


if __name__ == "__main__":
    raise SystemExit(main())
else:
    main_vm, app = build_app()

