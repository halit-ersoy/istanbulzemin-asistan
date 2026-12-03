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


def _find_openssl_exe() -> Optional[Path]:
    import shutil

    found = shutil.which("openssl")
    if found:
        return Path(found)
    candidates: list[Path] = []
    git_exe = os.getenv("ISTANBULZEMIN_GIT_EXE", "").strip()
    if git_exe:
        p_git = Path(git_exe).expanduser()
        candidates.append(p_git.parent.parent / "usr" / "bin" / "openssl.exe")
    local_app = os.getenv("LOCALAPPDATA", "").strip()
    if local_app:
        candidates.append(Path(local_app) / "Programs" / "Git" / "usr" / "bin" / "openssl.exe")
    candidates.extend(
        [
            Path(r"C:\Program Files\Git\usr\bin\openssl.exe"),
            Path(r"C:\Program Files (x86)\Git\usr\bin\openssl.exe"),
        ]
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _ensure_local_tls_cert(*, ssl_dir: Path, lan_ip: Optional[str] = None) -> Optional[tuple[Path, Path]]:
    env_cert = os.getenv("ISTANBULZEMIN_SSL_CERT", "").strip()
    env_key = os.getenv("ISTANBULZEMIN_SSL_KEY", "").strip()
    if env_cert and env_key:
        cp = Path(env_cert).expanduser()
        kp = Path(env_key).expanduser()
        if cp.is_file() and kp.is_file():
            return cp, kp

    cert_file = ssl_dir / "server.crt"
    key_file = ssl_dir / "server.key"
    if cert_file.is_file() and key_file.is_file():
        return cert_file, key_file

    openssl_exe = _find_openssl_exe()
    if openssl_exe is None:
        return None

    ssl_dir.mkdir(parents=True, exist_ok=True)
    san_entries = [
        "DNS:asistan.istanbulzemin.com",
        "DNS:*.istanbulzemin.com",
        "DNS:istanbulzemin.com",
        "DNS:localhost",
        "IP:127.0.0.1",
    ]
    try:
        host_name = socket.gethostname().strip()
        if host_name:
            san_entries.append(f"DNS:{host_name}")
    except Exception:
        pass
    if lan_ip:
        san_entries.append(f"IP:{lan_ip}")

    cfg_file = ssl_dir / "openssl-san.cnf"
    cfg_file.write_text(
        "\n".join(
            [
                "[req]",
                "distinguished_name = req_distinguished_name",
                "x509_extensions = v3_req",
                "prompt = no",
                "",
                "[req_distinguished_name]",
                "CN = asistan.istanbulzemin.com",
                "",
                "[v3_req]",
                f"subjectAltName = {','.join(san_entries)}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            str(openssl_exe),
            "req",
            "-x509",
            "-nodes",
            "-newkey",
            "rsa:2048",
            "-days",
            "3650",
            "-keyout",
            str(key_file),
            "-out",
            str(cert_file),
            "-config",
            str(cfg_file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode == 0 and cert_file.is_file() and key_file.is_file():
        return cert_file, key_file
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
    if _http_get_ok(version_url, timeout=0.4):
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
    defer_vector_connect: bool = False,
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
        defer_vector_connect=defer_vector_connect,
    )
    if start_watcher:
        vm.start_archive_automation(run_startup_reconcile=True)
    return vm, create_app(vm)


def main(argv: Optional[list[str]] = None) -> int:
    _configure_stdio()
    _maybe_reexec_in_venv()

    parser = argparse.ArgumentParser(description="İstanbulzemin AI Web Paneli Başlatıcısı")
    parser.add_argument("--host", default=os.getenv("ISTANBULZEMIN_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("ISTANBULZEMIN_PORT", "80")))
    parser.add_argument("--ssl-port", type=int, default=None, help="HTTPS portu (varsayılan: 443, devre dışı için 0)")
    parser.add_argument("--no-ssl", action="store_true", help="HTTPS (443) dinleyicisini başlatma")
    parser.add_argument("--no-browser", action="store_true", help="Tarayıcıyı otomatik açma")
    parser.add_argument("--no-ollama", action="store_true", help="Yerel Ollama'yı otomatik başlatma")
    parser.add_argument("--no-watcher", action="store_true", help="Arşiv dosya izleyicisini başlatma")
    args = parser.parse_args(argv)

    if args.no_ssl:
        effective_ssl_port = 0
    elif args.ssl_port is not None:
        effective_ssl_port = int(args.ssl_port)
    elif os.getenv("PYTEST_CURRENT_TEST"):
        effective_ssl_port = 0
    else:
        effective_ssl_port = int(os.getenv("ISTANBULZEMIN_SSL_PORT", "443"))
    if effective_ssl_port == args.port:
        effective_ssl_port = 0

    browser_host = "127.0.0.1" if args.host in {"0.0.0.0", "::", ""} else args.host
    app_url = f"http://{browser_host}:{args.port}" if args.port != 80 else f"http://{browser_host}"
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
            f"Farklı bir port için `--port 8000` kullanabilirsiniz.",
            file=sys.stderr,
        )
        return 1

    if args.no_ollama:
        os.environ["ISTANBULZEMIN_AUTO_START_OLLAMA"] = "0"

    ollama_proc: Optional[subprocess.Popen[Any]] = None
    vm: Any = None
    shutdown_state: dict[str, Any] = {"count": 0, "servers": [], "closing": False}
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
        for srv in shutdown_state.get("servers") or []:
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
        print("Arşiv kataloğu hazırlanıyor (vektör indeksi arka planda ısınacak)...")
        watch_flag = (not args.no_watcher) and (os.getenv("ISTANBULZEMIN_NO_WATCHER", "0") != "1")
        vm, fastapi_app = build_app(
            start_watcher=watch_flag,
            validate_roots=True,
            defer_vector_connect=True,
        )
        import asyncio
        import contextlib
        import uvicorn

        @contextlib.contextmanager
        def _shielded_capture_signals():
            _install_shield_handlers()
            try:
                yield
            finally:
                _install_shield_handlers()

        http_config = uvicorn.Config(fastapi_app, host=args.host, port=args.port)
        http_server = uvicorn.Server(http_config)
        http_server.capture_signals = _shielded_capture_signals  # type: ignore[method-assign]
        http_server.handle_exit = _shielded_signal_handler  # type: ignore[method-assign]
        servers_to_run: list[Any] = [http_server]

        lan_ip = _detect_lan_ipv4() if str(args.host).strip() in {"0.0.0.0", "::"} else None
        https_server: Any = None
        if effective_ssl_port > 0:
            if _is_port_open(args.host, effective_ssl_port):
                print(
                    f"Uyarı: HTTPS portu ({args.host}:{effective_ssl_port}) zaten kullanımda; yalnız HTTP ({args.port}) başlatılıyor.",
                    file=sys.stderr,
                )
            else:
                work_base = os.getenv("ISTANBULZEMIN_WORK_DIR", "").strip()
                ssl_dir = Path(work_base).expanduser() / "ssl" if work_base else (ROOT_DIR / "work" / "ssl")
                tls_pair = _ensure_local_tls_cert(ssl_dir=ssl_dir, lan_ip=lan_ip)
                if tls_pair is not None:
                    cert_file, key_file = tls_pair
                    https_config = uvicorn.Config(
                        fastapi_app,
                        host=args.host,
                        port=effective_ssl_port,
                        ssl_certfile=str(cert_file),
                        ssl_keyfile=str(key_file),
                    )
                    https_server = uvicorn.Server(https_config)
                    https_server.capture_signals = _shielded_capture_signals  # type: ignore[method-assign]
                    https_server.handle_exit = _shielded_signal_handler  # type: ignore[method-assign]
                    servers_to_run.append(https_server)
                else:
                    print(
                        "Uyarı: OpenSSL bulunamadı veya TLS sertifikası üretilemedi; yalnız HTTP başlatılıyor.",
                        file=sys.stderr,
                    )

        shutdown_state["servers"] = servers_to_run

        def _request_uvicorn_exit() -> None:
            watcher = getattr(getattr(vm, "archive_ops_vm", None), "watcher", None) if vm is not None else None
            if watcher is not None:
                try:
                    watcher.request_stop()
                except Exception:
                    pass
            for srv in shutdown_state.get("servers") or []:
                srv.should_exit = True
                srv.force_exit = False

        fastapi_app.state.shutdown_hook = _request_uvicorn_exit
        _install_shield_handlers()

        print(f"İstanbulzemin AI Sistem Yönetim Merkezi başlatılıyor: {app_url}")
        if str(args.host).strip() in {"0.0.0.0", "::"}:
            port_suffix = "" if args.port == 80 else f":{args.port}"
            ssl_suffix = "" if effective_ssl_port == 443 else f":{effective_ssl_port}"
            if lan_ip:
                print(f"Ağ üzerinden HTTP erişimi : http://{lan_ip}{port_suffix} (dinlenen: {args.host}:{args.port})")
                if https_server is not None:
                    print(f"Ağ üzerinden HTTPS erişimi: https://{lan_ip}{ssl_suffix} (dinlenen: {args.host}:{effective_ssl_port})")
            else:
                print(f"Ağ üzerinden erişim aktif (HTTP: {args.host}:{args.port})")
        elif https_server is not None:
            print(f"HTTPS aktif: https://{browser_host}:{effective_ssl_port}")
        print("Kapatmak için bu pencerede Ctrl+C tuşlarına basın.")
        if open_browser:
            _open_browser_when_ready(app_url)

        async def _serve_all() -> None:
            if https_server is None:
                await http_server.serve()
                return

            async def _run_https_safe() -> None:
                try:
                    await https_server.serve()
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:
                    print(
                        f"Uyarı: HTTPS ({effective_ssl_port}) başlatılamadı ({exc}); HTTP ({args.port}) çalışmaya devam ediyor.",
                        file=sys.stderr,
                        flush=True,
                    )

            await asyncio.gather(http_server.serve(), _run_https_safe())

        asyncio.run(_serve_all())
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

