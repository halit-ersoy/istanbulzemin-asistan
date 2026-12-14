"""İstanbulzemin AI — Kalıcı Arşiv İzleme, Kuyruk İşçisi ve Uzlaştırma Servisi (006).

Özellikler:
- Windows `ReadDirectoryChangesW` (ctypes, harici bağımlılıksız) + güvenli yoklama (polling) geri dönüşü.
- Geçici Office/tarayıcı/kopya dosyalarını eleme, olay birleştirme (coalesce) ve boyut/mtime kararlılık beklemesi.
- SQLite `archive_sources`, `archive_runs`, `archive_run_files` ve `archive_ingestion_queue` kalıcılığı.
- Süreçler arası tek işçi OS kilidi (`<db>.ingest.worker.lock`) ve çökme sonrası kurtarma.
- Çevrimdışı paylaşım korumalı artımlı uzlaştırma (offline kök boş sayılmaz, yalnız tam doğrulanmış çevrimdışı olmayan köklerde silme yapılır).
"""

from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, NamedTuple, Optional

from services.clock_service import resolve_timezone

from models.catalog_model import CatalogModel
from models.filesystem_model import IGNORED_DIRS
from models.ollama_model import OllamaModel, OperationPausedError
from models.schemas import FileHealthStatus
from models.settings_model import default_protected_runtime_paths
from services.ingestion_service import IngestionService

logger = logging.getLogger(__name__)

_TEMP_SUFFIXES = (
    ".tmp",
    ".temp",
    ".part",
    ".crdownload",
    ".partial",
    ".download",
    ".swp",
    ".swx",
    ".bak",
    ".lock",
    ".lck",
)
_IGNORED_FILENAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
_WORD_HEX_TMP_RE = re.compile(r"^[0-9a-f]{8}\.tmp$", re.IGNORECASE)
_BACKOFF_SECONDS = (2.0, 5.0, 15.0, 30.0, 60.0)


class _FileObservation(NamedTuple):
    size: int
    modified_ns: int
    created_ns: int


def _observe_file(path: Path) -> _FileObservation:
    stat = path.stat()
    # Birth time is available on Windows and some other platforms. ctime is not portable as a creation date.
    created_ns = getattr(stat, "st_birthtime_ns", -1)
    return _FileObservation(stat.st_size, stat.st_mtime_ns, created_ns)


_UNKNOWN_FILE = _FileObservation(-1, -1, -1)


def is_ignored_archive_path(
    path: Path | str,
    protected_paths: Optional[dict[str, Path]] = None,
) -> bool:
    """Geçici Office/tarayıcı/sistem dosyalarını veya korunan çalışma yollarını eler."""
    try:
        p = Path(path)
    except Exception:
        return True
    name = p.name
    low = name.lower()
    if not name or low in _IGNORED_FILENAMES:
        return True
    if name.startswith("~$") or name.startswith(".~") or name.startswith("~WRL"):
        return True
    if any(low.endswith(ext) for ext in _TEMP_SUFFIXES):
        return True
    if _WORD_HEX_TMP_RE.match(name):
        return True
    for part in p.parts:
        if part in IGNORED_DIRS:
            return True
    if protected_paths:
        try:
            resolved = p.resolve()
        except Exception:
            resolved = p
        for key, target in protected_paths.items():
            try:
                t_res = Path(target).resolve()
            except Exception:
                t_res = Path(target)
            if key == "db_path":
                if resolved == t_res or str(resolved).lower().startswith(str(t_res).lower()):
                    return True
            else:
                if resolved == t_res or resolved.is_relative_to(t_res):
                    return True
    return False


# ---------------------------------------------------------------------------
# Windows Native ReadDirectoryChangesW Wrapper (pure ctypes, stdlib-only)
# ---------------------------------------------------------------------------

if os.name == "nt":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _FILE_LIST_DIRECTORY = 0x0001
    _FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_FLAG_OVERLAPPED = 0x40000000
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_TIMEOUT = 0x00000102
    _ERROR_IO_PENDING = 997
    _ERROR_OPERATION_ABORTED = 995
    _NOTIFY_FLAGS = (
        0x00000001  # FILE_NOTIFY_CHANGE_FILE_NAME
        | 0x00000002  # FILE_NOTIFY_CHANGE_DIR_NAME
        | 0x00000008  # FILE_NOTIFY_CHANGE_SIZE
        | 0x00000010  # FILE_NOTIFY_CHANGE_LAST_WRITE
        | 0x00000040  # FILE_NOTIFY_CHANGE_CREATION
    )

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    class _FILE_NOTIFY_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("NextEntryOffset", wintypes.DWORD),
            ("Action", wintypes.DWORD),
            ("FileNameLength", wintypes.DWORD),
            ("FileName", wintypes.WCHAR * 1),
        ]

    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE

    _kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.CreateEventW.restype = wintypes.HANDLE

    _kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.ResetEvent.restype = wintypes.BOOL

    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD

    _kernel32.ReadDirectoryChangesW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_OVERLAPPED),
        wintypes.LPVOID,
    ]
    _kernel32.ReadDirectoryChangesW.restype = wintypes.BOOL

    _kernel32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
    ]
    _kernel32.GetOverlappedResult.restype = wintypes.BOOL

    _kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    _kernel32.CancelIoEx.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


class _WindowsReadDirWatcher:
    """Tek bir klasör ağacı için ReadDirectoryChangesW tabanlı olay dinleyicisi."""

    def __init__(
        self,
        source_id: str,
        root_path: str,
        on_events: Callable[[str, list[tuple[int, str]]], None],
        on_failure: Callable[[str, str], None],
    ) -> None:
        self.source_id = source_id
        self.root_path = root_path
        self.on_events = on_events
        self.on_failure = on_failure
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._dir_handle: Any = None
        self._event_handle: Any = None
        self._buf = ctypes.create_string_buffer(65536)
        self._overlapped = _OVERLAPPED() if os.name == "nt" else None

    def start(self) -> bool:
        if os.name != "nt":
            return False
        handle = _kernel32.CreateFileW(
            self.root_path,
            _FILE_LIST_DIRECTORY,
            _FILE_SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OVERLAPPED,
            None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            return False
        evt = _kernel32.CreateEventW(None, True, False, None)
        if not evt:
            _kernel32.CloseHandle(handle)
            return False
        self._dir_handle = handle
        self._event_handle = evt
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name=f"iz-rdcw-{self.source_id}",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        if os.name == "nt" and self._dir_handle:
            try:
                _kernel32.CancelIoEx(self._dir_handle, None)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        still_alive = bool(self._thread and self._thread.is_alive())
        if os.name == "nt" and not still_alive:
            if self._event_handle:
                try:
                    _kernel32.CloseHandle(self._event_handle)
                except Exception:
                    pass
                self._event_handle = None
            if self._dir_handle:
                try:
                    _kernel32.CloseHandle(self._dir_handle)
                except Exception:
                    pass
                self._dir_handle = None

    def _drain_pending_io(self) -> None:
        if os.name != "nt" or not self._dir_handle or self._overlapped is None:
            return
        try:
            _kernel32.CancelIoEx(self._dir_handle, ctypes.byref(self._overlapped))
        except Exception:
            pass
        transferred = wintypes.DWORD(0)
        try:
            _kernel32.GetOverlappedResult(
                self._dir_handle,
                ctypes.byref(self._overlapped),
                ctypes.byref(transferred),
                True,
            )
        except Exception:
            pass

    def _loop(self) -> None:
        buf_size = len(self._buf)
        overlapped = self._overlapped
        assert overlapped is not None

        while not self._stop_event.is_set():
            overlapped.Internal = 0
            overlapped.InternalHigh = 0
            overlapped.Offset = 0
            overlapped.OffsetHigh = 0
            overlapped.hEvent = self._event_handle
            _kernel32.ResetEvent(self._event_handle)
            ok = _kernel32.ReadDirectoryChangesW(
                self._dir_handle,
                self._buf,
                buf_size,
                True,
                _NOTIFY_FLAGS,
                None,
                ctypes.byref(overlapped),
                None,
            )
            err = ctypes.get_last_error()
            if not ok and err != _ERROR_IO_PENDING:
                if not self._stop_event.is_set():
                    self.on_failure(self.source_id, f"ReadDirectoryChangesW hata kodu={err}")
                break

            while True:
                if self._stop_event.is_set():
                    self._drain_pending_io()
                    return
                wait_rc = _kernel32.WaitForSingleObject(self._event_handle, 250)
                if wait_rc == _WAIT_TIMEOUT:
                    continue
                if wait_rc != _WAIT_OBJECT_0:
                    self._drain_pending_io()
                    if not self._stop_event.is_set():
                        self.on_failure(self.source_id, f"WaitForSingleObject hata={wait_rc}")
                    return
                transferred = wintypes.DWORD(0)
                res = _kernel32.GetOverlappedResult(
                    self._dir_handle,
                    ctypes.byref(overlapped),
                    ctypes.byref(transferred),
                    False,
                )
                if not res:
                    ov_err = ctypes.get_last_error()
                    if ov_err == _ERROR_IO_PENDING:
                        continue
                    if ov_err == _ERROR_OPERATION_ABORTED or self._stop_event.is_set():
                        return
                    self.on_failure(self.source_id, f"GetOverlappedResult hata={ov_err}")
                    return
                if transferred.value > 0:
                    raw_slice = bytes(self._buf[: int(transferred.value)])
                    events = self._parse_buffer(raw_slice)
                    if events and not self._stop_event.is_set():
                        try:
                            self.on_events(self.source_id, events)
                        except Exception as exc:
                            logger.debug("Watcher event callback error: %s", exc)
                break

    def _parse_buffer(self, raw_bytes: bytes) -> list[tuple[int, str]]:
        import struct

        out: list[tuple[int, str]] = []
        offset = 0
        total_len = len(raw_bytes)
        while offset + 12 <= total_len:
            next_entry_offset, action, name_bytes_len = struct.unpack_from("<III", raw_bytes, offset)
            name_start = offset + 12
            name_end = min(total_len, name_start + int(name_bytes_len))
            rel_name = raw_bytes[name_start:name_end].decode("utf-16-le", errors="replace")
            if rel_name:
                full_path = str(Path(self.root_path) / rel_name)
                out.append((int(action), full_path))
            if next_entry_offset == 0:
                break
            offset += int(next_entry_offset)
        return out


# ---------------------------------------------------------------------------
# Ana Arşiv İzleme, Kalıcı Çalıştırma ve Tek İşçi Servisi
# ---------------------------------------------------------------------------

RUN_KIND_LABELS = {
    "initial_scan": "İlk tarama",
    "file_update": "Tek dosya güncellemesi",
    "vector_reindex": "Yeniden vektörleme",
    "deep_analysis": "Derin analiz",
    "reconcile": "Kaynak uzlaştırma",
}


def _parse_utc_iso(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def format_eta_note_tr(eta_seconds: Optional[float]) -> str:
    if eta_seconds is None:
        return "Henüz ölçülmedi"
    sec = max(0, int(round(float(eta_seconds))))
    if sec < 60:
        return f"~{sec} sn"
    mins, rem_s = divmod(sec, 60)
    if mins < 60:
        return f"~{mins} dk {rem_s} sn" if rem_s else f"~{mins} dk"
    hrs, rem_m = divmod(mins, 60)
    return f"~{hrs} sa {rem_m} dk" if rem_m else f"~{hrs} sa"


RUN_RATE_WINDOW_SECONDS = 300.0


def _extract_run_summary_dict(run: dict[str, Any]) -> dict[str, Any]:
    raw_sum = run.get("summary")
    if isinstance(raw_sum, dict):
        return dict(raw_sum)
    raw_json = run.get("summary_json")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def compute_run_active_timing(
    run: dict[str, Any],
    *,
    now_dt: Optional[datetime] = None,
) -> tuple[Optional[float], Optional[float], float]:
    """Duraklatılan süreleri hariç tutarak toplam ve işleme etkin sürelerini (saniye) döner."""
    started_dt = _parse_utc_iso(run.get("started_at"))
    if started_dt is None:
        return None, None, 0.0

    summary = _extract_run_summary_dict(run)
    timing = summary.get("timing") if isinstance(summary.get("timing"), dict) else {}
    paused_total = max(0.0, float(timing.get("paused_total_sec") or 0.0))
    paused_since_dt = _parse_utc_iso(timing.get("paused_since"))
    finished_dt = _parse_utc_iso(run.get("finished_at"))

    if finished_dt is not None:
        ref_dt = finished_dt
    elif str(run.get("status") or "") == "paused" and paused_since_dt is not None:
        ref_dt = paused_since_dt
    else:
        ref_dt = now_dt or datetime.now(timezone.utc)

    effective_paused = paused_total
    if paused_since_dt is not None and ref_dt > paused_since_dt:
        effective_paused += (ref_dt - paused_since_dt).total_seconds()

    total_elapsed = max(0.0, round((ref_dt - started_dt).total_seconds() - effective_paused, 1))

    proc_started_dt = _parse_utc_iso(timing.get("processing_started_at"))
    if proc_started_dt is not None:
        paused_before_proc = max(0.0, float(timing.get("paused_before_proc_sec") or 0.0))
        proc_paused = max(0.0, effective_paused - paused_before_proc)
        proc_elapsed = max(0.0, round((ref_dt - proc_started_dt).total_seconds() - proc_paused, 3))
    else:
        proc_elapsed = total_elapsed
    return total_elapsed, proc_elapsed, effective_paused


class WorkerLockConflictError(RuntimeError):
    """Başka bir süreç veya durdurulmakta olan işçi arşiv yazma sahipliğini elinde tutuyor."""

    def __init__(self, message: str, *, worker_state: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.worker_state = dict(worker_state or {})


_INDEX_TIMEZONE = resolve_timezone("Europe/Istanbul")[1]


def archive_index_window(now: datetime) -> tuple[bool, Optional[datetime]]:
    """Return whether indexing is open and its next start when it is closed."""
    local = now.astimezone(_INDEX_TIMEZONE)
    if local.weekday() == 6 or local.hour < 8 or local.hour >= 22:
        return True, None
    return False, local.replace(hour=22, minute=0, second=0, microsecond=0)


class ArchiveWatcherService:
    """Kalıcı arka plan arşiv tarama, otomatik dosya izleme ve kuyruk işçisi."""

    def __init__(
        self,
        engine: Any,
        *,
        poll_interval_sec: float = 3.0,
        unc_poll_interval_sec: float = 10.0,
        stability_window_sec: float = 0.8,
        reconcile_interval_sec: float = 60.0,
        min_free_disk_mb: float = 150.0,
        require_vector_sync: bool = False,
        enqueue_deep_jobs: Optional[bool] = None,
        use_native_watcher: bool = True,
        force_polling: bool = False,
        indexing_schedule: bool = False,
        daytime_throttle: bool = False,
        clock: Optional[Callable[[], datetime]] = None,
        offline_probe: Optional[Callable[[str], bool]] = None,
        rdcw_probe: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self.engine = engine
        self.poll_interval_sec = max(0.05, float(poll_interval_sec))
        self.unc_poll_interval_sec = max(0.05, float(unc_poll_interval_sec))
        self.stability_window_sec = max(0.05, float(stability_window_sec))
        self.reconcile_interval_sec = max(0.2, float(reconcile_interval_sec))
        self.min_free_disk_mb = max(0.0, float(min_free_disk_mb))
        self.require_vector_sync = bool(require_vector_sync)
        self.enqueue_deep_jobs = enqueue_deep_jobs
        self.use_native_watcher = bool(use_native_watcher) and not bool(force_polling)
        self.force_polling = bool(force_polling)
        self._offline_probe = offline_probe
        self._rdcw_probe = rdcw_probe
        self.indexing_schedule = bool(indexing_schedule or daytime_throttle)
        self.daytime_throttle = bool(daytime_throttle)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._index_control_lock = threading.RLock()
        self._pause_reason = ""
        self._schedule_needs_pause = False
        self._schedule_thread: Optional[threading.Thread] = None

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._pause_event = threading.Event()
        self._state_lock = threading.RLock()
        self._worker_thread: Optional[threading.Thread] = None
        self._poll_thread: Optional[threading.Thread] = None
        self._native_watchers: dict[str, _WindowsReadDirWatcher] = {}
        self._scan_threads: dict[str, threading.Thread] = {}
        self._active_file_run_id: dict[str, str] = {}
        self._poll_snapshots: dict[str, dict[str, _FileObservation]] = {}
        self._last_poll_at: dict[str, float] = {}
        self._last_reconcile_at: float = 0.0
        self._os_lock_handle: Any = None
        self._worker_status: str = "stopped"
        self._worker_error: Optional[str] = None
        self._lock_conflict: bool = False
        self._is_running: bool = False
        self._stop_requested: bool = False
        self._paused: bool = False
        self._pausing: bool = False
        self._stop_logged_once: bool = False
        self._active_job_info: Optional[dict[str, Any]] = None
        self._reconcile_needed_sources: set[str] = set()
        self._run_rate_samples: dict[str, deque[tuple[float, int]]] = {}
        self._progress_seq: int = 0
        self._progress_cond = threading.Condition()

    def _bump_progress(self) -> int:
        with self._progress_cond:
            self._progress_seq += 1
            seq = self._progress_seq
            self._progress_cond.notify_all()
            return seq

    def wait_for_progress(self, last_seq: int, timeout: float = 0.5) -> int:
        with self._progress_cond:
            if self._progress_seq == last_seq:
                self._progress_cond.wait(timeout=max(0.02, float(timeout)))
            return self._progress_seq

    def _tracked_threads(self) -> list[threading.Thread]:
        out: list[threading.Thread] = []
        for t in (self._poll_thread, self._worker_thread, self._schedule_thread, *list(self._scan_threads.values())):
            if t is not None:
                out.append(t)
        return out

    def _alive_tracked_threads(self, *, exclude_current: bool = True) -> list[threading.Thread]:
        cur = threading.current_thread()
        return [
            t for t in self._tracked_threads()
            if t.is_alive() and not (exclude_current and t is cur)
        ]

    @property
    def is_running(self) -> bool:
        return (
            self._is_running
            and not self._stop_requested
            and bool([t for t in self._tracked_threads() if t.is_alive()])
        )

    @property
    def is_paused(self) -> bool:
        return bool(self._pause_event.is_set() or self._paused)

    def _index_window(self) -> tuple[bool, Optional[datetime]]:
        if self.indexing_schedule and not self.daytime_throttle:
            return archive_index_window(self._clock())
        return True, None

    def _daytime_limited(self) -> bool:
        return self.daytime_throttle and not archive_index_window(self._clock())[0]

    def _foreground_search_active(self) -> bool:
        return self.daytime_throttle and getattr(self.engine.ollama, "interactive_query_active", False)

    def _is_pause_requested(self) -> bool:
        return self._pause_event.is_set() or not self._index_window()[0]

    def _is_cancelled(self) -> bool:
        return bool(self._stop_event.is_set() or self._stop_requested or self._is_pause_requested())

    def _record_pause_reason(self, cat: CatalogModel, reason: str) -> None:
        if self.indexing_schedule:
            with cat.atomic(label="archive_index_control"):
                cat._conn.execute(
                    "INSERT INTO archive_index_control (id, pause_reason) VALUES (1, ?) "
                    "ON CONFLICT(id) DO UPDATE SET pause_reason = excluded.pause_reason",
                    (reason,),
                )
        self._pause_reason = reason

    def _pause_note(self) -> str:
        if self._pause_reason == "manual":
            return "Kullanıcı tarafından duraklatıldı"
        if self._pause_reason == "schedule" or not self._index_window()[0]:
            return "Çalışma saatleri dışında. İndeksleme saat 22.00'de devam edecek."
        return "Kullanıcı tarafından duraklatıldı"

    def _apply_index_schedule(self) -> None:
        with self._index_control_lock:
            if self._stop_event.is_set() or self._stop_requested or self._pause_reason == "manual":
                return
            if not self._index_window()[0]:
                if self._pause_reason != "schedule" or self._schedule_needs_pause:
                    self._schedule_needs_pause = True
                    self._pause(wait=False, timeout=0, reason="schedule")
                    self._schedule_needs_pause = False
            elif self._pause_reason == "schedule" or self._schedule_needs_pause:
                # Don't overlap a still-stopping discovery with the resumed run.
                if self._pausing:
                    return
                self._resume()
                self._schedule_needs_pause = False

    def _index_schedule_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    self._apply_index_schedule()
                except Exception:
                    logger.exception("Arşiv çalışma saatleri geçişi uygulanamadı.")
                self._stop_event.wait(1.0)
        finally:
            self._maybe_finalize_stop(exiting_self=True)

    def describe_active_work(self) -> str:
        with self._state_lock:
            job = dict(self._active_job_info) if self._active_job_info else None
            alive = [t.name for t in self._alive_tracked_threads(exclude_current=True)]
        parts: list[str] = []
        if job:
            parts.append(
                f"dosya={job.get('file_name') or job.get('file_path')}, "
                f"run_id={job.get('run_id') or '-'}, queue_id={job.get('queue_id') or '-'}"
            )
        if alive:
            parts.append(f"iş parçacıkları={','.join(alive)}")
        return "; ".join(parts) if parts else "etkin yazıcı yok"

    def request_stop(self) -> dict[str, Any]:
        """Kapanış bayraklarını bloklamadan yükseltir; etkin yazıcı çıkmadan OS kilidini bırakmaz."""
        self._stop_event.set()
        self._wake_event.set()
        with self._state_lock:
            self._stop_requested = True
            watchers = list(self._native_watchers.values())
            self._native_watchers.clear()
            if self._alive_tracked_threads():
                self._worker_status = "stopping"
        for w in watchers:
            try:
                w.stop()
            except Exception:
                pass
        return self.get_worker_state()

    def _protected_paths(self) -> dict[str, Path]:
        db_p = getattr(self.engine.catalog, "db_path", ":memory:")
        vs = getattr(self.engine, "vector_store", None)
        qd_p = getattr(vs, "location", None) if vs is not None else None
        if qd_p in {":memory:", "remote", None}:
            qd_p = None
        return default_protected_runtime_paths(db_path=db_p, qdrant_path=qd_p)

    def _new_catalog(self) -> tuple[CatalogModel, bool]:
        """İş parçacığı güvenli kısa/işçi bağlantısı döner; `(catalog, should_close)`."""
        db_path = str(getattr(self.engine.catalog, "db_path", ":memory:"))
        if db_path == ":memory:":
            return self.engine.catalog, False
        cat = CatalogModel(db_path=db_path)
        bound_file = getattr(self.engine.catalog, "_bound_profile_file", None)
        bound_name = getattr(self.engine.catalog, "_bound_profile_name", None)
        if bound_file and bound_name:
            cat.bind_active_profile(bound_file, bound_name)
        return cat, True

    def _is_source_online(self, root_path: str) -> tuple[bool, Optional[str]]:
        if self._offline_probe is not None:
            try:
                if not bool(self._offline_probe(root_path)):
                    return False, "Kaynak çevrimdışı (erişilemiyor)."
            except Exception as exc:
                return False, f"Kaynak erişim hatası: {exc}"
        p = Path(root_path)
        try:
            if not p.exists() or not p.is_dir():
                return False, "Kaynak dizini bulunamadı veya çevrimdışı."
            with os.scandir(p) as it:
                for _ in it:
                    break
            return True, None
        except PermissionError as exc:
            return False, f"Okuma izni reddedildi: {exc}"
        except OSError as exc:
            return False, f"Kaynak bağlantısı yok / OS hatası: {exc}"

    def _effective_poll_interval(self, source_type: str) -> float:
        return self.unc_poll_interval_sec if source_type == "unc" else self.poll_interval_sec

    @staticmethod
    def _error_scopes_from_walk_errors(walk_errors: list[dict[str, str]]) -> list[Path]:
        scopes: list[Path] = []
        for we in walk_errors:
            raw = str(we.get("path") or "").strip()
            if not raw:
                continue
            try:
                scopes.append(Path(raw).resolve())
            except Exception:
                scopes.append(Path(raw))
        return scopes

    @staticmethod
    def _is_path_in_error_scopes(file_path: str | Path, error_scopes: list[Path]) -> bool:
        if not error_scopes:
            return False
        try:
            fp = Path(file_path).resolve()
        except Exception:
            fp = Path(file_path)
        for scope in error_scopes:
            try:
                if fp == scope or fp.is_relative_to(scope):
                    return True
            except Exception:
                s_str = os.path.normcase(str(scope))
                f_str = os.path.normcase(str(fp))
                if f_str == s_str or f_str.startswith(s_str.rstrip("\\/") + os.sep):
                    return True
        return False

    def _walk_root_safely(
        self,
        root: str | Path,
        *,
        protected: Optional[dict[str, Path]] = None,
        on_progress: Optional[Callable[[int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> tuple[dict[str, _FileObservation], list[dict[str, str]], bool]:
        """Alt klasör listeleme (`onerror`) ve dosya `stat()` hatalarını kaydetmeye devam ederek güvenle yürür."""
        walk_errors: list[dict[str, str]] = []
        root_p = Path(root)
        protected_dirs: list[Path] = []
        if protected:
            for key, target in protected.items():
                if key == "db_path":
                    continue
                try:
                    protected_dirs.append(Path(target).resolve())
                except Exception:
                    protected_dirs.append(Path(target))

        def _is_protected_dir(dir_path: Path) -> bool:
            if not protected_dirs:
                return False
            try:
                res = dir_path.resolve()
            except Exception:
                res = dir_path
            for t_res in protected_dirs:
                try:
                    if res == t_res or res.is_relative_to(t_res):
                        return True
                except Exception:
                    pass
            return False

        def _record_err(path_str: str, stage: str, exc: BaseException) -> None:
            walk_errors.append({
                "path": str(path_str),
                "stage": stage,
                "error": f"{type(exc).__name__}: {exc}",
            })

        def _on_walk_error(exc: OSError) -> None:
            err_path = getattr(exc, "filename", None) or str(root_p)
            _record_err(str(err_path), "list_dir", exc)

        def _cancelled() -> bool:
            if self._stop_event.is_set() or self._stop_requested:
                return True
            if cancel_check is not None:
                try:
                    return bool(cancel_check())
                except Exception:
                    return False
            return False

        files_map: dict[str, _FileObservation] = {}
        try:
            for dp, dns, fns in os.walk(root_p, onerror=_on_walk_error):
                if _cancelled():
                    is_paused_abort = self._pause_event.is_set() and not (self._stop_event.is_set() or self._stop_requested)
                    walk_errors.append({
                        "path": str(dp),
                        "stage": "paused" if is_paused_abort else "stopped",
                        "error": (
                            "Kullanıcı tarafından duraklatıldığı için tarama bekletildi."
                            if is_paused_abort
                            else "Durdurma istendiği için tarama tamamlanmadı."
                        ),
                    })
                    return files_map, walk_errors, False
                dns[:] = [
                    d for d in dns
                    if d not in IGNORED_DIRS and not _is_protected_dir(Path(dp) / d)
                ]
                for fn in sorted(fns):
                    if _cancelled():
                        is_paused_abort = self._pause_event.is_set() and not (self._stop_event.is_set() or self._stop_requested)
                        walk_errors.append({
                            "path": str(dp),
                            "stage": "paused" if is_paused_abort else "stopped",
                            "error": (
                                "Kullanıcı tarafından duraklatıldığı için tarama bekletildi."
                                if is_paused_abort
                                else "Durdurma istendiği için tarama tamamlanmadı."
                            ),
                        })
                        return files_map, walk_errors, False
                    fp = Path(dp) / fn
                    if is_ignored_archive_path(fp, protected):
                        continue
                    try:
                        res_fp = str(fp.resolve())
                        files_map[res_fp] = _observe_file(fp)
                        if on_progress is not None:
                            try:
                                on_progress(len(files_map), res_fp)
                            except Exception:
                                pass
                    except OSError as exc:
                        _record_err(str(fp), "stat", exc)
        except OSError as exc:
            _record_err(str(root_p), "walk", exc)
        return files_map, walk_errors, (len(walk_errors) == 0)

    def _run_vector_cleanup_pass(self, cat: CatalogModel, *, due_only: bool = False) -> dict[str, Any]:
        try:
            has_jobs = bool(
                hasattr(cat, "list_pending_vector_cleanup_jobs")
                and cat.list_pending_vector_cleanup_jobs(limit=1, due_only=due_only)
            )
            has_staged = bool(
                hasattr(cat, "has_pending_staged_vector_cleanups")
                and cat.has_pending_staged_vector_cleanups(due_only=due_only)
            )
            if not has_jobs and not has_staged:
                return {"cleaned": 0, "activated": 0, "failed": 0, "pending": 0, "errors": []}
            ing = self._build_worker_ingestion(cat)
            return ing.run_pending_vector_cleanups(due_only=due_only)
        except Exception as exc:
            return {"cleaned": 0, "activated": 0, "failed": 0, "pending": 0, "errors": [str(exc)]}

    def _acquire_worker_os_lock(self) -> tuple[bool, Optional[str]]:
        db_path = str(getattr(self.engine.catalog, "db_path", ":memory:"))
        if db_path == ":memory:":
            return True, None
        lock_path = Path(db_path + ".ingest.worker.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_path, "a+b")
        try:
            fh.seek(0, 2)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._os_lock_handle = fh
            return True, None
        except Exception as exc:
            try:
                fh.close()
            except Exception:
                pass
            return False, f"Başka bir arşiv alım işçisi zaten etkin ({lock_path.name}): {exc}"

    def _release_worker_os_lock(self) -> None:
        fh = self._os_lock_handle
        self._os_lock_handle = None
        if fh is None:
            return
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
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

    def _maybe_finalize_stop(self, *, exiting_self: bool = False) -> dict[str, Any]:
        released = False
        with self._state_lock:
            cur = threading.current_thread()
            self._scan_threads = {
                rid: t for rid, t in self._scan_threads.items() if t.is_alive()
            }
            still_alive = [
                t for t in self._tracked_threads()
                if t.is_alive() and not (exiting_self and t is cur)
            ]
            if still_alive:
                if self._stop_requested:
                    self._worker_status = "stopping"
                return self.get_worker_state()
            if self._stop_requested or not self._is_running:
                had_lock = self._os_lock_handle is not None
                self._is_running = False
                self._worker_status = "stopped"
                self._stop_requested = False
                self._paused = False
                self._pausing = False
                self._pause_event.clear()
                self._stop_logged_once = False
                self._active_job_info = None
                self._stop_event.clear()
                self._release_worker_os_lock()
                released = had_lock
        if released:
            logger.info(
                "[%s] Arşiv işçisi tüm etkin yazıcıları tamamladı ve OS kilidini bıraktı.",
                datetime.now(timezone.utc).isoformat(),
            )
        return self.get_worker_state()

    def build_readonly_sources_snapshot(self, catalog: Optional[CatalogModel] = None) -> list[dict[str, Any]]:
        """SQLite'a hiç yazmadan ve işçi başlatmadan etkin kaynak anlık görüntüsünü döner."""
        cat = catalog or self.engine.catalog
        roots = list(getattr(self.engine.security_policy, "allowed_roots", []) or [])
        persisted = [dict(s) for s in cat.list_archive_sources(active_only=True)]
        by_root: dict[str, dict[str, Any]] = {
            CatalogModel._normalize_source_root(s["root_path"]): s
            for s in persisted
        }
        out: list[dict[str, Any]] = list(persisted)
        now_iso = datetime.now(timezone.utc).isoformat()
        for root in roots:
            norm_root = CatalogModel._normalize_source_root(root)
            if norm_root in by_root:
                continue
            is_unc = norm_root.startswith(r"\\") or norm_root.startswith("//")
            stype = "unc" if is_unc else "local"
            online, err = self._is_source_online(norm_root)
            interval = (
                round(self.stability_window_sec + 1.0, 2)
                if (self.use_native_watcher and not is_unc and online)
                else round(self._effective_poll_interval(stype) + self.stability_window_sec, 2)
            )
            src_hash = hashlib.sha1(norm_root.encode("utf-8", errors="ignore")).hexdigest()[:12]
            virtual_src = {
                "source_id": f"src_{src_hash}",
                "name": Path(norm_root).name or norm_root,
                "root_path": norm_root,
                "source_type": stype,
                "read_only": 1,
                "watch_enabled": 1,
                "watch_mode": "read_directory_changes" if (self.use_native_watcher and not is_unc and online) else "polling",
                "max_detection_interval_sec": interval,
                "status": "online" if online else "offline",
                "last_error": err,
                "is_active": 1,
                "created_at": now_iso,
                "updated_at": now_iso,
                "unpersisted_root": True,
            }
            by_root[norm_root] = virtual_src
            out.append(virtual_src)
        return out

    def sync_allowed_roots_to_sources(self, catalog: Optional[CatalogModel] = None) -> list[dict[str, Any]]:
        cat = catalog or self.engine.catalog
        roots = list(getattr(self.engine.security_policy, "allowed_roots", []) or [])
        protected = self._protected_paths()
        existing_by_root = {
            CatalogModel._normalize_source_root(s["root_path"]): dict(s)
            for s in cat.list_archive_sources(active_only=False)
        }
        out: list[dict[str, Any]] = []
        for root in roots:
            norm_root = CatalogModel._normalize_source_root(root)
            is_unc = norm_root.startswith(r"\\") or norm_root.startswith("//")
            stype = "unc" if is_unc else "local"
            online, err = self._is_source_online(norm_root)
            existing = existing_by_root.get(norm_root) or {}
            if online and str(existing.get("status") or "") == "partial":
                next_status = "partial"
                next_err = existing.get("last_error")
            else:
                next_status = "online" if online else "offline"
                next_err = err
            watch_mode = "read_directory_changes" if (self.use_native_watcher and not is_unc and online) else "polling"
            interval = (
                round(self.stability_window_sec + 1.0, 2)
                if (self.use_native_watcher and not is_unc and online)
                else round(self._effective_poll_interval(stype) + self.stability_window_sec, 2)
            )
            ro_val = existing.get("read_only")
            we_val = existing.get("watch_enabled")
            if (
                existing
                and int(existing.get("is_active") or 0) == 1
                and int(1 if ro_val is None else ro_val) == 1
                and int(1 if we_val is None else we_val) == 1
                and str(existing.get("source_type") or "") == stype
                and str(existing.get("watch_mode") or "") == watch_mode
                and abs(float(existing.get("max_detection_interval_sec") or 0.0) - float(interval)) < 1e-6
                and str(existing.get("status") or "") == next_status
                and (existing.get("last_error") or None) == (next_err or None)
            ):
                src = existing
            else:
                src = cat.upsert_archive_source(
                    root_path=norm_root,
                    source_type=stype,
                    read_only=True,
                    watch_enabled=True,
                    watch_mode=watch_mode,
                    max_detection_interval_sec=interval,
                    status=next_status,
                    last_error=next_err,
                )
            # İlk kaynak eşlemesinde başlangıç snapshot'ını almıyoruz; reconcile yakalasın
            _ = protected
            out.append(src)
        return out

    def ensure_roots_registered(self, roots: list[Path]) -> list[dict[str, Any]]:
        """İzin politikasınca geçerli ve var olan yeni dizinleri kaynak listesine ekler ve izlemeye alır."""
        existing_roots: list[Path] = []
        for raw_r in list(getattr(self.engine.security_policy, "allowed_roots", []) or []):
            try:
                existing_roots.append(Path(raw_r).expanduser().resolve())
            except Exception:
                pass
        added = False
        for raw in roots:
            try:
                r = Path(raw).expanduser().resolve()
            except Exception:
                continue
            if not self.engine.security_policy.is_path_allowed(r):
                continue
            if not (r.exists() and r.is_dir()):
                continue
            already_covered = any(ar == r or ar in r.parents for ar in existing_roots)
            if not already_covered:
                existing_roots.append(r)
                added = True
        if added:
            self.engine.security_policy.allowed_roots = existing_roots
        sources = self.sync_allowed_roots_to_sources(self.engine.catalog)
        if added and self.is_running:
            self._attach_watchers(defer_initial_snapshot=True)
        return sources

    def start(self, *, run_startup_reconcile: bool = True) -> dict[str, Any]:
        with self._index_control_lock, self._state_lock:
            if self._worker_status == "stopping" or self._alive_tracked_threads():
                self._lock_conflict = True
                self._worker_error = "Arşiv işçisi kapanıyor; mevcut yazıcı çıkana kadar yeni işçi başlatılamaz."
                return self.get_worker_state()
            if self.is_running:
                return self.get_worker_state()
            self._stop_event.clear()
            self._wake_event.clear()
            self._stop_requested = False
            self._stop_logged_once = False
            self._lock_conflict = False
            self._worker_error = None

            acquired, lock_err = self._acquire_worker_os_lock()
            if not acquired:
                self._lock_conflict = True
                self._worker_status = "conflict"
                self._worker_error = lock_err
                return self.get_worker_state()

            recovery = self.engine.catalog.recover_interrupted_archive_runs_and_queue()

            paused_row = self.engine.catalog._conn.execute(
                "SELECT 1 FROM archive_runs WHERE status = 'paused' LIMIT 1"
            ).fetchone()
            active_row = self.engine.catalog._conn.execute(
                "SELECT 1 FROM archive_runs WHERE status IN ('discovering', 'running') LIMIT 1"
            ).fetchone()
            start_paused = bool(paused_row and not active_row)
            self._pause_reason = ""
            if self.indexing_schedule:
                saved = self.engine.catalog._conn.execute(
                    "SELECT pause_reason FROM archive_index_control WHERE id = 1"
                ).fetchone()
                self._pause_reason = str(saved[0]) if saved else ("manual" if start_paused else "")
                self._schedule_needs_pause = not self._index_window()[0]
                start_paused = bool(self._pause_reason or self._schedule_needs_pause)

            self._is_running = True
            self._pausing = False
            if start_paused:
                self._pause_event.set()
                self._paused = True
                self._worker_status = "paused"
            else:
                self._pause_event.clear()
                self._paused = False
                self._worker_status = "running"
            vector_cleanup = (
                {} if self.indexing_schedule and start_paused else self._run_vector_cleanup_pass(self.engine.catalog)
            )
            self.sync_allowed_roots_to_sources(self.engine.catalog)
            self._attach_watchers(defer_initial_snapshot=True)
            self._last_reconcile_at = 0.0 if run_startup_reconcile else time.monotonic()

            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="iz-ingest-worker",
                daemon=True,
            )
            self._poll_thread = threading.Thread(
                target=self._poll_and_reconcile_loop,
                name="iz-archive-poll",
                daemon=True,
            )
            self._worker_thread.start()
            self._poll_thread.start()
            if self.indexing_schedule:
                self._schedule_thread = threading.Thread(
                    target=self._index_schedule_loop, name="iz-archive-schedule", daemon=True
                )
                self._schedule_thread.start()

            return {**self.get_worker_state(), "recovery": recovery, "vector_cleanup": vector_cleanup}

    def stop(self, timeout: Optional[float] = None) -> dict[str, Any]:
        self.request_stop()
        with self._state_lock:
            alive_start = self._alive_tracked_threads()
            should_log = bool(alive_start) and not self._stop_logged_once
            if should_log:
                self._stop_logged_once = True
            desc = self.describe_active_work() if should_log else ""
        if should_log:
            logger.info(
                "[%s] Arşiv işçisi kapatılıyor; etkin yazıcı/izleyici bekleniyor (%s).",
                datetime.now(timezone.utc).isoformat(),
                desc,
            )

        deadline = None if timeout is None else (time.monotonic() + max(0.0, float(timeout)))
        while True:
            alive = self._alive_tracked_threads()
            if not alive:
                break
            if deadline is not None and time.monotonic() >= deadline:
                logger.warning(
                    "[%s] Arşiv işçisi durdurma zaman aşımına ulaştı; OS kilidi etkin iş parçacıkları çıkana kadar korunuyor (%s).",
                    datetime.now(timezone.utc).isoformat(),
                    self.describe_active_work(),
                )
                break
            for t in alive:
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    t.join(timeout=rem)
                else:
                    t.join(timeout=0.25)

        return self._maybe_finalize_stop()

    def get_worker_state(self) -> dict[str, Any]:
        alive_names = [t.name for t in self._tracked_threads() if t.is_alive()]
        window_open, next_start = self._index_window()
        return {
            "indexing_schedule": self.indexing_schedule,
            "daytime_throttle": self.daytime_throttle,
            "indexing_mode": "low" if self._daytime_limited() else "full",
            "waiting_for_search": self._foreground_search_active(),
            "indexing_window_open": window_open,
            "next_indexing_start": next_start.isoformat() if next_start else None,
            "pause_reason": self._pause_reason or ("" if window_open else "schedule"),
            "is_running": self.is_running,
            "status": self._worker_status,
            "is_paused": self.is_paused,
            "pause_requested": bool(self._pausing),
            "stop_requested": bool(self._stop_requested),
            "lock_conflict": self._lock_conflict,
            "lock_owned": self._os_lock_handle is not None,
            "alive_threads": alive_names,
            "active_job": dict(self._active_job_info) if self._active_job_info else None,
            "last_error": self._worker_error,
            "native_watchers": sorted(self._native_watchers.keys()),
            "poll_interval_sec": self.poll_interval_sec,
            "unc_poll_interval_sec": self.unc_poll_interval_sec,
            "stability_window_sec": self.stability_window_sec,
            "reconcile_interval_sec": self.reconcile_interval_sec,
            "min_free_disk_mb": self.min_free_disk_mb,
        }

    def _attach_watchers(self, *, defer_initial_snapshot: bool = False) -> None:
        cat = self.engine.catalog
        sources = cat.list_archive_sources(active_only=True)
        protected = self._protected_paths()
        for src in sources:
            sid = str(src["source_id"])
            root = str(src["root_path"])
            stype = str(src.get("source_type") or "local")
            if not src.get("watch_enabled", 1):
                continue
            online, err = self._is_source_online(root)
            if not online:
                cat.update_archive_source_state(
                    sid,
                    status="offline",
                    watch_mode="polling",
                    max_detection_interval_sec=round(self._effective_poll_interval(stype) + self.stability_window_sec, 2),
                    last_error=err,
                )
                continue

            if sid in self._native_watchers:
                continue

            use_rdcw = self.use_native_watcher and os.name == "nt"
            if use_rdcw and self._rdcw_probe is not None:
                try:
                    use_rdcw = bool(self._rdcw_probe(root))
                except Exception:
                    use_rdcw = False

            started_native = False
            if use_rdcw:
                watcher = _WindowsReadDirWatcher(
                    source_id=sid,
                    root_path=root,
                    on_events=self._handle_native_events,
                    on_failure=self._handle_native_failure,
                )
                started_native = watcher.start()
                if started_native:
                    self._native_watchers[sid] = watcher

            if started_native:
                cat.update_archive_source_state(
                    sid,
                    status="online",
                    watch_mode="read_directory_changes",
                    max_detection_interval_sec=round(self.stability_window_sec + 0.5, 2),
                    last_error=None,
                )
            else:
                cat.update_archive_source_state(
                    sid,
                    status="online",
                    watch_mode="polling",
                    max_detection_interval_sec=round(self._effective_poll_interval(stype) + self.stability_window_sec, 2),
                    last_error=None,
                )
            # Başlangıç dosya durum tablosunu arka plan döngüsü/uzlaştırmaya bırakabilir;
            # aksi halde büyük arşivlerde HTTP sunucusu açılışı dakika bazında gecikir.
            if not defer_initial_snapshot and self._index_window()[0] and sid not in self._poll_snapshots:
                snap, walk_errors, _ = self._walk_root_safely(root, protected=protected)
                if walk_errors:
                    cat.update_archive_source_state(
                        sid,
                        status="partial",
                        last_error=f"Kısmi klasör/dosya erişim hatası ({len(walk_errors)} hata): {walk_errors[0]['path']} - {walk_errors[0]['error']}",
                    )
                self._poll_snapshots[sid] = snap

    def _handle_native_events(self, source_id: str, events: list[tuple[int, str]]) -> None:
        if not self._index_window()[0]:
            self._reconcile_needed_sources.add(source_id)
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        if self._pause_event.is_set() or self._pausing or self._stop_event.is_set() or self._stop_requested:
            self._reconcile_needed_sources.add(source_id)
            cat, should_close = self._new_catalog()
            try:
                cat.update_archive_source_state(source_id, last_event_at=now_iso)
            finally:
                if should_close:
                    cat.close()
            return
        cat, should_close = self._new_catalog()
        protected = self._protected_paths()
        try:
            any_enqueued = False
            for action, raw_path in events:
                p = Path(raw_path)
                if is_ignored_archive_path(p, protected):
                    continue
                if action in (2, 4):  # removed / renamed_old
                    self._reconcile_needed_sources.add(source_id)
                    continue
                if not p.exists() or not p.is_file():
                    continue
                resolved_str = str(p.resolve())
                if not self.engine.security_policy.is_path_allowed(resolved_str):
                    continue
                try:
                    obs = _observe_file(p)
                except OSError:
                    obs = _UNKNOWN_FILE

                self._poll_snapshots.setdefault(source_id, {})[resolved_str] = obs
                ev_name = {1: "created", 3: "modified", 5: "renamed"}.get(action, "modified")
                run_id = self._ensure_run_for_watcher_file(cat, source_id, resolved_str)
                cat.enqueue_ingestion_item(
                    source_id=source_id,
                    file_path=resolved_str,
                    event_type=ev_name,
                    reason="watcher_event",
                    wait_reason="Dosya yazım kararlılığı bekleniyor.",
                    status="waiting_stable",
                    stage="stability_wait",
                    observed_size=obs.size,
                    observed_mtime_ns=obs.modified_ns,
                    observed_created_ns=obs.created_ns,
                    run_id=run_id,
                )
                any_enqueued = True
            cat.update_archive_source_state(source_id, last_event_at=now_iso)
            if any_enqueued:
                self._wake_event.set()
        finally:
            if should_close:
                cat.close()

    def _handle_native_failure(self, source_id: str, detail: str) -> None:
        with self._state_lock:
            w = self._native_watchers.pop(source_id, None)
        if w:
            try:
                w.stop()
            except Exception:
                pass
        cat, should_close = self._new_catalog()
        try:
            src = next((s for s in cat.list_archive_sources(active_only=False) if s["source_id"] == source_id), None)
            stype = str((src or {}).get("source_type") or "local")
            cat.update_archive_source_state(
                source_id,
                watch_mode="polling",
                max_detection_interval_sec=round(self._effective_poll_interval(stype) + self.stability_window_sec, 2),
                last_error=f"Doğal izleyici polling moduna geçti: {detail}",
            )
            self._reconcile_needed_sources.add(source_id)
        finally:
            if should_close:
                cat.close()

    def _ensure_run_for_watcher_file(self, cat: CatalogModel, source_id: str, file_path: str) -> str:
        """Aktif bir tarama varsa geç eklenen dosya sayar; yoksa otomatik `file_update` çalışmasına bağlar."""
        active_rows = cat._conn.execute(
            """
            SELECT run_id, run_kind, source_id, roots_json, discovery_complete, late_added_files
            FROM archive_runs
            WHERE status IN ('discovering', 'running')
            ORDER BY started_at DESC
            """
        ).fetchall()
        for r in active_rows:
            if r["run_kind"] == "initial_scan" and r["discovery_complete"]:
                try:
                    roots = [Path(rp).resolve() for rp in (cat.get_archive_run(r["run_id"]) or {}).get("roots", [])]
                except Exception:
                    roots = []
                fp = Path(file_path).resolve()
                if (r["source_id"] and r["source_id"] == source_id) or any(fp == rt or fp.is_relative_to(rt) for rt in roots):
                    existing_rf = cat._conn.execute(
                        "SELECT id FROM archive_run_files WHERE run_id = ? AND file_path = ?",
                        (r["run_id"], file_path),
                    ).fetchone()
                    cat.upsert_archive_run_file(
                        run_id=r["run_id"],
                        file_path=file_path,
                        source_id=source_id,
                        outcome="pending",
                        stage="stability_wait",
                        wait_reason="Tarama sürerken sonradan eklendi; işlenmek üzere sıraya alındı.",
                    )
                    if not existing_rf:
                        cat.update_archive_run(
                            r["run_id"],
                            late_added_files=int(r["late_added_files"] or 0) + 1,
                        )
                    cat.recalculate_archive_run_counters(r["run_id"])
                    return str(r["run_id"])

        # Aktif file_update çalışması var mı?
        for r in active_rows:
            if r["run_kind"] == "file_update" and (r["source_id"] == source_id or r["source_id"] is None):
                cat.upsert_archive_run_file(
                    run_id=str(r["run_id"]),
                    file_path=file_path,
                    source_id=source_id,
                    outcome="pending",
                    stage="stability_wait",
                    wait_reason="Otomatik izleme ile algılandı; yazım kararlılığı bekleniyor.",
                )
                cat.recalculate_archive_run_counters(str(r["run_id"]))
                return str(r["run_id"])

        prof = getattr(self.engine, "runtime_profile", {}) or {}
        run = cat.create_archive_run(
            run_kind="file_update",
            source_id=source_id,
            roots=[file_path],
            vector_profile_name=prof.get("profile_name"),
            vector_model=getattr(self.engine.ollama, "embedding_model", None),
            status="running",
        )
        rid = str(run["run_id"])
        cat.update_archive_run(rid, discovery_complete=1, total_files=1, discovered_files=1, current_stage="stability_wait")
        cat.upsert_archive_run_file(
            run_id=rid,
            file_path=file_path,
            source_id=source_id,
            outcome="pending",
            stage="stability_wait",
            wait_reason="Otomatik izleme ile algılandı; yazım kararlılığı bekleniyor.",
        )
        cat.recalculate_archive_run_counters(rid)
        return rid

    def _poll_source_once(self, cat: CatalogModel, src: dict[str, Any]) -> None:
        if self._stop_event.is_set() or self._stop_requested or self._pause_event.is_set() or self._pausing:
            return
        sid = str(src["source_id"])
        root = str(src["root_path"])
        stype = str(src.get("source_type") or "local")
        prev_status = str(src.get("status") or "online")
        online, err = self._is_source_online(root)

        if not online:
            if prev_status != "offline":
                cat.update_archive_source_state(sid, status="offline", last_error=err)
            # Çevrimdışı ise asla snapshot sıfırlama veya belge silme!
            if sid in self._native_watchers:
                w = self._native_watchers.pop(sid, None)
                if w:
                    w.stop()
            return

        if prev_status == "offline":
            cat.update_archive_source_state(sid, status="online", last_error=None)
            self._reconcile_needed_sources.add(sid)
            self._attach_watchers(defer_initial_snapshot=True)

        # Polling modundaysa veya recheck gerekiyorsa walk snapshot karşılaştır
        protected = self._protected_paths()

        def defer_poll() -> bool:
            return self._is_cancelled() or self._foreground_search_active()

        now_snap, walk_errors, _ = self._walk_root_safely(
            root,
            protected=protected,
            cancel_check=defer_poll,
        )
        if defer_poll():
            self._last_poll_at.pop(sid, None)
            return

        error_scopes = self._error_scopes_from_walk_errors(walk_errors)
        prev_snap = self._poll_snapshots.get(sid)
        if walk_errors:
            err_msg = f"Kısmi klasör/dosya erişim hatası ({len(walk_errors)} hata): {walk_errors[0]['path']} - {walk_errors[0]['error']}"
            cat.update_archive_source_state(sid, status="partial", last_error=err_msg)
            if prev_snap is not None:
                for old_p, old_sig in prev_snap.items():
                    if old_p not in now_snap and self._is_path_in_error_scopes(old_p, error_scopes):
                        now_snap[old_p] = old_sig
        elif prev_status == "partial":
            cat.update_archive_source_state(sid, status="online", last_error=None)
            self._reconcile_needed_sources.add(sid)

        if prev_snap is None:
            self._poll_snapshots[sid] = now_snap
            return

        any_new = False
        now_iso = datetime.now(timezone.utc).isoformat()
        for fpath, sig in now_snap.items():
            old_sig = prev_snap.get(fpath)
            if old_sig != sig:
                if not self.engine.security_policy.is_path_allowed(fpath):
                    continue
                ev = "created" if old_sig is None else "modified"
                rid = self._ensure_run_for_watcher_file(cat, sid, fpath)
                cat.enqueue_ingestion_item(
                    source_id=sid,
                    file_path=fpath,
                    event_type=ev,
                    reason="poll_change",
                    wait_reason="Dosya yazım kararlılığı bekleniyor.",
                    status="waiting_stable",
                    stage="stability_wait",
                    observed_size=sig.size,
                    observed_mtime_ns=sig.modified_ns,
                    observed_created_ns=sig.created_ns,
                    run_id=rid,
                )
                any_new = True
        unexplained_missing = any(
            (old_p not in now_snap) and (not self._is_path_in_error_scopes(old_p, error_scopes))
            for old_p in prev_snap
        )
        if unexplained_missing:
            self._reconcile_needed_sources.add(sid)
        self._poll_snapshots[sid] = now_snap
        if any_new:
            cat.update_archive_source_state(sid, last_event_at=now_iso)
            self._wake_event.set()
        _ = stype

    def _poll_and_reconcile_loop(self) -> None:
        cat, should_close = self._new_catalog()
        try:
            while not self._stop_event.is_set():
                if self._is_pause_requested() or self._pausing or self._foreground_search_active():
                    self._stop_event.wait(min(0.25, self.poll_interval_sec))
                    continue
                now_m = time.monotonic()
                sources = cat.list_archive_sources(active_only=True)
                for src in sources:
                    if self._is_cancelled() or self._foreground_search_active():
                        break
                    sid = str(src["source_id"])
                    stype = str(src.get("source_type") or "local")
                    has_native = sid in self._native_watchers and src.get("status") == "online"
                    # Doğal izleyici varken de yalnızca ağ bağlantısını kontrol etmek veya polling modunda tarama yapmak için aralık uygula
                    due_interval = self._effective_poll_interval(stype) if not has_native else max(2.0, self._effective_poll_interval(stype))
                    last_p = self._last_poll_at.get(sid, 0.0)
                    if (now_m - last_p) >= due_interval:
                        self._last_poll_at[sid] = now_m
                        if not has_native:
                            self._poll_source_once(cat, src)
                        else:
                            online, err = self._is_source_online(str(src["root_path"]))
                            if not online and src.get("status") != "offline":
                                cat.update_archive_source_state(sid, status="offline", last_error=err)
                                w = self._native_watchers.pop(sid, None)
                                if w:
                                    w.stop()

                if not self._is_cancelled() and not self._pausing and not self._foreground_search_active() and (
                    (now_m - self._last_reconcile_at) >= self.reconcile_interval_sec or self._reconcile_needed_sources
                ):
                    self._last_reconcile_at = now_m
                    pending_sids = list(self._reconcile_needed_sources)
                    self._reconcile_needed_sources.clear()
                    try:
                        if pending_sids:
                            for psid in pending_sids:
                                if self._is_cancelled() or self._pausing or self._foreground_search_active():
                                    self._reconcile_needed_sources.add(psid)
                                    continue
                                self.reconcile_sources(source_id=psid, catalog=cat, create_run=False)
                        else:
                            self.reconcile_sources(catalog=cat, create_run=False)
                    except Exception as exc:
                        logger.debug("Periyodik uzlaştırma hatası: %s", exc)

                self._stop_event.wait(min(0.25, self.poll_interval_sec))
        finally:
            if should_close:
                cat.close()
            self._maybe_finalize_stop(exiting_self=True)

    def _promote_stable_items(self, cat: CatalogModel) -> int:
        rows = cat.list_ingestion_queue(limit=200, statuses=["waiting_stable"])
        if not rows:
            return 0
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        promoted = 0
        for row in rows:
            qid = int(row["id"])
            fpath = Path(str(row["file_path"]))
            sid = str(row["source_id"])
            if not fpath.exists() or not fpath.is_file():
                # Geçici ad yeniden adlandırılmış veya silinmiş olabilir
                cat._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET status = 'skipped', stage = 'done',
                        wait_reason = 'Geçici veya taşınan dosya artık diskte yok.',
                        completed_at = ?, updated_at = ?
                    WHERE id = ? AND status = 'waiting_stable'
                    """,
                    (now_iso, now_iso, qid),
                )
                cat._conn.commit()
                if row.get("run_id"):
                    cat.upsert_archive_run_file(
                        run_id=str(row["run_id"]),
                        file_path=str(fpath),
                        source_id=sid,
                        outcome="skipped",
                        stage="done",
                        wait_reason="Dosya diskten kaldırıldı veya yeniden adlandırıldı.",
                    )
                    self._maybe_finalize_run(cat, str(row["run_id"]))
                continue

            try:
                cur_size, cur_mtime, cur_created = _observe_file(fpath)
            except OSError as exc:
                cat._conn.execute(
                    "UPDATE archive_ingestion_queue SET wait_reason = ?, updated_at = ? WHERE id = ?",
                    (f"Dosya bilgisi okunamadı: {exc}", now_iso, qid),
                )
                cat._conn.commit()
                continue

            if (
                cur_size != int(row["observed_size"])
                or cur_mtime != int(row["observed_mtime_ns"])
                or (row["observed_created_ns"] >= 0 and cur_created != row["observed_created_ns"])
            ):
                cat._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET observed_size = ?, observed_mtime_ns = ?, observed_created_ns = ?, stable_since = ?,
                        wait_reason = 'Dosya halen yazılıyor; kararlılık penceresi sıfırlandı.',
                        updated_at = ?
                    WHERE id = ? AND status = 'waiting_stable'
                    """,
                    (cur_size, cur_mtime, cur_created, now_iso, now_iso, qid),
                )
                cat._conn.commit()
                continue

            stable_since_raw = row.get("stable_since") or row.get("first_seen_at") or now_iso
            try:
                stable_dt = datetime.fromisoformat(str(stable_since_raw))
                if stable_dt.tzinfo is None:
                    stable_dt = stable_dt.replace(tzinfo=timezone.utc)
            except Exception:
                stable_dt = now_dt

            if (now_dt - stable_dt).total_seconds() < self.stability_window_sec:
                continue

            # Okuma kilidi testi (salt-okunur 1 bayt yoklama)
            try:
                with open(fpath, "rb") as probe_f:
                    probe_f.read(1)
            except OSError as exc:
                cat._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET wait_reason = ?, stable_since = ?, updated_at = ?
                    WHERE id = ? AND status = 'waiting_stable'
                    """,
                    (f"Dosya kilitli / başka işlem tarafından açık: {exc}", now_iso, now_iso, qid),
                )
                cat._conn.commit()
                continue

            cat._conn.execute(
                """
                UPDATE archive_ingestion_queue
                SET status = 'pending', stage = 'queued',
                    wait_reason = 'Kararlı ve okunabilir; tek ağır işçide sıra bekliyor.',
                    enqueued_at = COALESCE(enqueued_at, ?),
                    observed_created_ns = ?, updated_at = ?
                WHERE id = ? AND status = 'waiting_stable'
                """,
                (now_iso, cur_created, now_iso, qid),
            )
            cat._conn.commit()
            promoted += 1
        return promoted

    def _next_ready_queue_item(self, cat: CatalogModel) -> Optional[dict[str, Any]]:
        if self._is_pause_requested() or self._pausing:
            return None
        now_iso = datetime.now(timezone.utc).isoformat()
        # Compare the newest eligible item of each status without sorting the full queue.
        candidates = []
        for status in ("pending", "retry_wait"):
            row = cat._conn.execute(
                """
                SELECT q.* FROM archive_ingestion_queue q
                LEFT JOIN archive_runs r ON r.run_id = q.run_id
                WHERE q.status = ?
                  AND (? = 'pending' OR q.next_retry_at IS NULL OR q.next_retry_at <= ?)
                  AND (r.status IS NULL OR r.status != 'paused')
                ORDER BY MAX(q.observed_mtime_ns, q.observed_created_ns) DESC, q.id
                LIMIT 1
                """,
                (status, status, now_iso),
            ).fetchone()
            if row:
                candidates.append(dict(row))
        return max(
            candidates,
            key=lambda row: (max(row["observed_mtime_ns"], row["observed_created_ns"]), -row["id"]),
            default=None,
        )

    def _build_worker_ingestion(self, cat: CatalogModel) -> IngestionService:
        vs = self.engine.vector_store
        return IngestionService(
            cat,
            self.engine.security_policy,
            self.engine.filesystem,
            self.engine.structure_service,
            self.engine.ollama,
            self.engine.build_hierarchical_profiles,
            self.engine.use_structural_chunking,
            vector_store=vs,
        )

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        if isinstance(exc, PermissionError) and "izin verilmeyen arşiv yolu" in msg:
            return False
        if isinstance(exc, OSError):
            return True
        transient_markers = (
            "qdrant",
            "ollama",
            "bağlantı",
            "erişilemiyor",
            "devre dışı",
            "değişti",
            "disk",
            "kilitli",
            "timeout",
            "zaman aşımı",
            "connection",
            "refused",
            "eksik",
        )
        return any(m in msg for m in transient_markers)

    def _check_free_disk_ok(self) -> tuple[bool, float]:
        if self.min_free_disk_mb <= 0:
            return True, 999999.0
        db_p = str(getattr(self.engine.catalog, "db_path", ":memory:"))
        probe = Path(db_p).parent if db_p != ":memory:" else Path.cwd()
        try:
            usage = shutil.disk_usage(probe)
            free_mb = usage.free / (1024 * 1024)
            return free_mb >= self.min_free_disk_mb, round(free_mb, 1)
        except Exception:
            return True, 999999.0

    def _process_one_item(self, cat: CatalogModel, item: dict[str, Any]) -> None:
        if self._is_cancelled():
            return
        qid = int(item["id"])
        fpath = str(item["file_path"])
        sid = str(item["source_id"])
        run_id = item.get("run_id")
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()

        # Profil geçişi kilidi kontrolü
        try:
            from services.profile_switch_service import is_db_write_gated
            if cat.db_path != ":memory:" and is_db_write_gated(cat.db_path):
                cat._conn.execute(
                    "UPDATE archive_ingestion_queue SET wait_reason = ?, updated_at = ? WHERE id = ?",
                    ("Embedding profil değişimi tamamlanıyor; işlem bekliyor.", now_iso, qid),
                )
                cat._conn.commit()
                return
        except Exception:
            pass

        disk_ok, free_mb = self._check_free_disk_ok()
        if not disk_ok:
            retry_at = (now_dt + timedelta(seconds=10)).isoformat()
            msg = f"Disk alanı yetersiz ({free_mb:.1f} MB boş < {self.min_free_disk_mb:.0f} MB); alan açılınca tekrar denenecek."
            cat._conn.execute(
                """
                UPDATE archive_ingestion_queue
                SET status = 'retry_wait', stage = 'disk_check',
                    next_retry_at = ?, last_error = ?, wait_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                (retry_at, msg, msg, now_iso, qid),
            )
            cat._conn.commit()
            if run_id:
                cat.upsert_archive_run_file(
                    run_id=str(run_id),
                    file_path=fpath,
                    source_id=sid,
                    outcome="retry_queued",
                    stage="disk_check",
                    error_message=msg,
                    wait_reason=msg,
                )
                self._maybe_finalize_run(cat, str(run_id))
            return

        # Başlangıç stat kaydet (işlem sırasında değişim tespiti için)
        try:
            start_sig = _observe_file(Path(fpath))
        except OSError:
            start_sig = _UNKNOWN_FILE

        with self._state_lock:
            self._active_job_info = {
                "queue_id": qid,
                "file_path": fpath,
                "file_name": Path(fpath).name,
                "run_id": str(run_id) if run_id else None,
                "source_id": sid,
                "stage": "inspecting",
                "chunks_expected": int(item.get("chunks_expected") or 0),
                "chunks_written": int(item.get("chunks_written") or 0),
                "started_at": now_iso,
            }

        try:
            cat._conn.execute(
                """
                UPDATE archive_ingestion_queue
                SET status = 'processing', stage = 'inspecting',
                    wait_reason = 'Belge inceleniyor ve çıkarılıyor.',
                    started_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now_iso, now_iso, qid),
            )
            cat._conn.commit()
            if run_id:
                cat.upsert_archive_run_file(
                    run_id=str(run_id),
                    file_path=fpath,
                    source_id=sid,
                    outcome="processing",
                    stage="inspecting",
                    wait_reason=None,
                )
                cat.update_archive_run(str(run_id), current_file=Path(fpath).name, current_stage="inspecting")
            self._bump_progress()
        except Exception:
            with self._state_lock:
                self._active_job_info = None
            raise

        stage_throttle = [0.0]

        def _on_stage(ev: dict[str, Any]) -> None:
            st_name = str(ev.get("stage") or "processing")
            c_exp = ev.get("chunks_expected")
            c_wr = ev.get("chunks_written")
            with self._state_lock:
                if self._active_job_info is not None:
                    self._active_job_info["stage"] = st_name
                    if c_exp is not None:
                        self._active_job_info["chunks_expected"] = max(
                            int(self._active_job_info.get("chunks_expected") or 0),
                            int(c_exp),
                        )
                    if c_wr is not None:
                        self._active_job_info["chunks_written"] = int(c_wr)
            now_m = time.monotonic()
            force = st_name in {"extract", "embed", "sqlite_commit", "qdrant_sync", "done"}
            if not force and (now_m - stage_throttle[0]) < 0.15:
                return
            stage_throttle[0] = now_m
            stage_reasons = {
                "inspecting": "Dosya bütünlüğü ve özet kontrol ediliyor.",
                "extract": "Metin ve tablolar çıkarılıyor.",
                "embed": "Embedding vektörleri hesaplanıyor.",
                "sqlite_commit": "Katalog ve FTS5 indeksine yazılıyor.",
                "qdrant_sync": "Qdrant vektör deposuna yazılıyor.",
                "deep_enqueue": "Derin analiz kuyruğuna ekleniyor.",
                "done": "Tamamlandı.",
            }
            sets = ["stage = ?", "wait_reason = ?", "updated_at = ?"]
            vals: list[Any] = [st_name, stage_reasons.get(st_name, st_name), datetime.now(timezone.utc).isoformat()]
            if c_exp is not None:
                sets.append("chunks_expected = MAX(chunks_expected, ?)")
                vals.append(int(c_exp))
            if c_wr is not None:
                sets.append("chunks_written = ?")
                vals.append(int(c_wr))
            vals.append(qid)
            cat._conn.execute(f"UPDATE archive_ingestion_queue SET {', '.join(sets)} WHERE id = ?", tuple(vals))
            cat._conn.commit()
            if run_id:
                cat.upsert_archive_run_file(
                    run_id=str(run_id),
                    file_path=fpath,
                    source_id=sid,
                    outcome="processing",
                    stage=st_name,
                    chunks_expected=int(c_exp or 0),
                    chunks_written=int(c_wr or 0),
                )
                agg = cat._conn.execute(
                    "SELECT COALESCE(SUM(chunks_expected), 0) AS ce, COALESCE(SUM(chunks_written), 0) AS cw "
                    "FROM archive_run_files WHERE run_id = ?",
                    (str(run_id),),
                ).fetchone()
                run_patch: dict[str, Any] = {
                    "current_file": Path(fpath).name,
                    "current_stage": st_name,
                    "chunks_expected": int(agg["ce"]) if agg else int(c_exp or 0),
                    "chunks_written": int(agg["cw"]) if agg else int(c_wr or 0),
                }
                cat.update_archive_run(str(run_id), **run_patch)
            self._bump_progress()

        ing = self._build_worker_ingestion(cat)
        try:
            ingest_kwargs: dict[str, Any] = {
                "use_remote_embeddings": True,
                "stage_callback": _on_stage,
                "source_id": sid,
                "require_vector_sync": self.require_vector_sync,
                "enqueue_deep_jobs": self.enqueue_deep_jobs,
            }
            try:
                ing_sig = inspect.signature(ing.ingest_file)
                if "cancel_check" in ing_sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in ing_sig.parameters.values()
                ):
                    ingest_kwargs["cancel_check"] = self._is_pause_requested
            except (TypeError, ValueError):
                pass
            res = ing.ingest_file(fpath, **ingest_kwargs)
            rec = res["record"]
            vec = res.get("vector") or {}
            doc_id = res.get("doc_id")
            ver_id = res.get("version_id")
            pts_exp = int(vec.get("expected_points") or 0)
            pts_wr = int(vec.get("written_points") or 0)
            vec_status = str(vec.get("vector_status") or "not_applicable")

            # Eşzamanlı dosya değişimi kontrolü
            cur_row = cat._conn.execute("SELECT status FROM archive_ingestion_queue WHERE id = ?", (qid,)).fetchone()
            try:
                end_sig = _observe_file(Path(fpath))
            except OSError:
                end_sig = start_sig

            done_iso = datetime.now(timezone.utc).isoformat()
            if (cur_row and cur_row["status"] == "waiting_stable") or (start_sig != _UNKNOWN_FILE and end_sig != start_sig):
                cat._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET status = 'waiting_stable', stage = 'stability_wait',
                        observed_size = ?, observed_mtime_ns = ?, observed_created_ns = ?, stable_since = ?,
                        wait_reason = 'İşlem sırasında dosya yeniden değişti; tekrar doğrulama bekliyor.',
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (*end_sig, done_iso, done_iso, qid),
                )
                cat._conn.commit()
                if run_id:
                    cat.upsert_archive_run_file(
                        run_id=str(run_id),
                        file_path=fpath,
                        source_id=sid,
                        outcome="pending",
                        stage="stability_wait",
                        wait_reason="İşlem sırasında dosya değişti; tekrar işlenecek.",
                    )
                return

            if rec.health_status in {FileHealthStatus.UNSUPPORTED, FileHealthStatus.EMPTY}:
                q_status = "skipped"
                outcome = "skipped"
            elif rec.health_status in {FileHealthStatus.CORRUPTED, FileHealthStatus.ENCRYPTED, FileHealthStatus.ACCESS_DENIED}:
                q_status = "failed"
                outcome = "failed"
            elif res.get("changed"):
                q_status = "completed"
                outcome = "succeeded"
            else:
                q_status = "unchanged"
                outcome = "unchanged"

            is_act_pending = vec_status == "activation_pending" and q_status in {"completed", "unchanged"}
            done_stage = "activation_pending" if is_act_pending else "done"
            done_wait_reason = (
                "Yeni vektör sürümü için Qdrant etkinleştirmesi bekleniyor."
                if is_act_pending
                else ""
            )

            cat._conn.execute(
                """
                UPDATE archive_ingestion_queue
                SET status = ?, stage = ?,
                    doc_id = ?, version_id = ?, last_sha256 = ?,
                    chunks_expected = ?, chunks_written = ?,
                    wait_reason = ?, last_error = ?,
                    completed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    q_status,
                    done_stage,
                    doc_id,
                    ver_id,
                    rec.sha256,
                    pts_exp,
                    pts_wr,
                    done_wait_reason,
                    rec.status_detail if outcome == "failed" else vec.get("error"),
                    done_iso,
                    done_iso,
                    qid,
                ),
            )
            cat._conn.commit()

            if run_id:
                cat.upsert_archive_run_file(
                    run_id=str(run_id),
                    file_path=fpath,
                    source_id=sid,
                    outcome=outcome,
                    stage=done_stage,
                    health_status=rec.health_status.value,
                    vector_status=vec_status,
                    chunks_expected=pts_exp,
                    chunks_written=pts_wr,
                    error_message=rec.status_detail if outcome == "failed" else vec.get("error"),
                    wait_reason=done_wait_reason,
                    doc_id=doc_id,
                    version_id=ver_id,
                )
                if res.get("deep_enqueued"):
                    run_now = cat.get_archive_run(str(run_id)) or {}
                    cat.update_archive_run(
                        str(run_id),
                        deep_analysis_enqueued=int(run_now.get("deep_analysis_enqueued") or 0) + int(res["deep_enqueued"]),
                    )
                self._maybe_finalize_run(cat, str(run_id))
                if self._is_pause_requested() and not (self._stop_event.is_set() or self._stop_requested):
                    cur_run = cat.get_archive_run(str(run_id))
                    if cur_run and cur_run.get("status") in {"discovering", "running"}:
                        self._run_rate_samples.pop(str(run_id), None)
                        cat.update_archive_run(
                            str(run_id),
                            status="paused",
                            current_stage="paused",
                            current_file=None,
                            eta_measured=False,
                            eta_seconds=None,
                            eta_note=self._pause_note(),
                            summary_json=self._paused_summary_json(cat, str(run_id), cur_run),
                            finished_at=None,
                        )
                        self._bump_progress()

        except OperationPausedError:
            pause_iso = datetime.now(timezone.utc).isoformat()
            wait_msg = "Kullanıcı tarafından duraklatıldı; devam ettirildiğinde kaldığı yerden sürecek."
            cat._conn.execute(
                """
                UPDATE archive_ingestion_queue
                SET status = 'pending', stage = 'queued',
                    wait_reason = ?, started_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (wait_msg, pause_iso, qid),
            )
            cat._conn.commit()
            if run_id:
                cat.upsert_archive_run_file(
                    run_id=str(run_id),
                    file_path=fpath,
                    source_id=sid,
                    outcome="pending",
                    stage="queued",
                    wait_reason=wait_msg,
                )
                cat.recalculate_archive_run_counters(str(run_id))
                cur_run = cat.get_archive_run(str(run_id))
                if cur_run and cur_run.get("status") in {"discovering", "running", "paused"}:
                    self._run_rate_samples.pop(str(run_id), None)
                    cat.update_archive_run(
                        str(run_id),
                        status="paused",
                        current_stage="paused",
                        current_file=None,
                        eta_measured=False,
                        eta_seconds=None,
                        eta_note=self._pause_note(),
                        summary_json=self._paused_summary_json(cat, str(run_id), cur_run),
                        finished_at=None,
                    )
            self._bump_progress()

        except Exception as exc:
            err_str = str(exc)
            fail_iso = datetime.now(timezone.utc).isoformat()
            attempt = int(item.get("attempt_count") or 0) + 1
            max_ret = int(item.get("max_retries") or 5)
            retryable = self._is_transient_error(exc) and attempt < max_ret
            if retryable:
                delay = _BACKOFF_SECONDS[min(attempt - 1, len(_BACKOFF_SECONDS) - 1)]
                retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
                wait_msg = f"Geçici hata ({attempt}/{max_ret}); {int(delay)} sn sonra tekrar denenecek: {err_str}"
                cat._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET status = 'retry_wait', stage = 'retry_wait',
                        attempt_count = ?, next_retry_at = ?,
                        last_error = ?, wait_reason = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (attempt, retry_at, err_str, wait_msg, fail_iso, qid),
                )
                cat._conn.commit()
                if run_id:
                    cat.upsert_archive_run_file(
                        run_id=str(run_id),
                        file_path=fpath,
                        source_id=sid,
                        outcome="retry_queued",
                        stage="retry_wait",
                        error_message=err_str,
                        wait_reason=wait_msg,
                    )
                    self._maybe_finalize_run(cat, str(run_id))
            else:
                wait_msg = f"İşlenemedi ({err_str}); 'Tekrar dene' ile yeniden kuyruğa alınabilir."
                cat._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET status = 'failed', stage = 'error',
                        attempt_count = ?, last_error = ?, wait_reason = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (attempt, err_str, wait_msg, fail_iso, qid),
                )
                cat._conn.commit()
                try:
                    ing.record_failure(fpath, err_str)
                except Exception:
                    pass
                if run_id:
                    cat.upsert_archive_run_file(
                        run_id=str(run_id),
                        file_path=fpath,
                        source_id=sid,
                        outcome="failed",
                        stage="error",
                        error_message=err_str,
                        wait_reason=wait_msg,
                    )
                    self._maybe_finalize_run(cat, str(run_id))
        finally:
            with self._state_lock:
                self._active_job_info = None
                if self._pausing and not any(t.is_alive() for t in self._scan_threads.values()):
                    self._pausing = False
                    self._paused = True
                    self._worker_status = "paused"
            self._bump_progress()

    @staticmethod
    def _merge_run_timing(run_or_summary: Optional[dict[str, Any]], **timing_updates: Any) -> dict[str, Any]:
        summary = _extract_run_summary_dict(run_or_summary or {})
        timing = dict(summary.get("timing") or {}) if isinstance(summary.get("timing"), dict) else {}
        for key, val in timing_updates.items():
            if val is None:
                timing.pop(key, None)
            else:
                timing[key] = val
        summary["timing"] = timing
        return summary

    def _paused_summary_json(
        self,
        cat: CatalogModel,
        run_id: str,
        cur_run: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        run_obj = cur_run or cat.get_archive_run(str(run_id)) or {}
        summary = _extract_run_summary_dict(run_obj)
        timing = dict(summary.get("timing") or {}) if isinstance(summary.get("timing"), dict) else {}
        if not timing.get("paused_since"):
            timing["paused_since"] = datetime.now(timezone.utc).isoformat()
        summary["timing"] = timing
        return summary

    def _resumed_summary_json(
        self,
        run_obj: Optional[dict[str, Any]],
        now_dt: Optional[datetime] = None,
    ) -> dict[str, Any]:
        run_data = run_obj or {}
        summary = _extract_run_summary_dict(run_data)
        timing = dict(summary.get("timing") or {}) if isinstance(summary.get("timing"), dict) else {}
        paused_total = max(0.0, float(timing.get("paused_total_sec") or 0.0))
        paused_since_dt = _parse_utc_iso(timing.get("paused_since"))
        ref_dt = now_dt or datetime.now(timezone.utc)
        if paused_since_dt is not None and ref_dt > paused_since_dt:
            paused_total += (ref_dt - paused_since_dt).total_seconds()
        timing["paused_total_sec"] = round(paused_total, 3)
        timing.pop("paused_since", None)
        summary["timing"] = timing
        return summary

    def _maybe_finalize_run(self, cat: CatalogModel, run_id: str) -> None:
        run = cat.recalculate_archive_run_counters(run_id)
        if not run:
            return
        total = int(run.get("total_files") or 0)
        processed = int(run.get("processed_files") or 0)
        retry_pending = int(run.get("retry_pending_files") or 0)
        failed = int(run.get("failed_files") or 0)

        discovery_failed_row = cat._conn.execute(
            "SELECT COUNT(*) AS cnt FROM archive_run_files WHERE run_id = ? AND stage = 'discovery' AND outcome = 'failed'",
            (run_id,),
        ).fetchone()
        discovery_failed = int(discovery_failed_row["cnt"]) if discovery_failed_row else 0

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        patch: dict[str, Any] = {}
        if processed > 0:
            now_m = time.monotonic()
            samples = self._run_rate_samples.setdefault(run_id, deque(maxlen=40))
            while samples and (now_m - samples[0][0]) > RUN_RATE_WINDOW_SECONDS:
                samples.popleft()
            if samples and samples[-1][1] > processed:
                samples.clear()
            if not samples or samples[-1][1] != processed:
                samples.append((now_m, processed))
            summary = _extract_run_summary_dict(run)
            timing = summary.get("timing") if isinstance(summary.get("timing"), dict) else {}
            previous_count = timing.get("last_progress_files")
            if previous_count != processed:
                timing_update = {"last_progress_files": processed}
                if (previous_count is not None and processed > previous_count) or not timing.get("last_progress_at"):
                    timing_update["last_progress_at"] = now_iso
                patch["summary_json"] = self._merge_run_timing(run, **timing_update)
            if len(samples) >= 3 and (samples[-1][0] - samples[0][0]) >= 0.35:
                win_dt = samples[-1][0] - samples[0][0]
                win_files = samples[-1][1] - samples[0][1]
                spd = win_files / win_dt
            else:
                spd = None
            patch["speed_files_per_sec"] = spd
            rem = max(0, total - processed)
            if rem > 0 and spd:
                eta = round(rem / spd, 1)
                patch["eta_seconds"] = eta
                patch["eta_measured"] = True
                patch["eta_note"] = f"{format_eta_note_tr(eta)} (ölçülen hıza göre)"
            elif rem == 0:
                patch["eta_seconds"] = 0.0
                patch["eta_measured"] = True
                patch["eta_note"] = "Tamamlandı"
            else:
                patch["eta_seconds"] = None
                patch["eta_measured"] = False
                patch["eta_note"] = "İşlem hızı ölçülüyor…"
        else:
            patch["eta_measured"] = False
            patch["eta_seconds"] = None
            patch["eta_note"] = "İşlem hızı ölçülüyor…" if run.get("discovery_complete") else "Henüz ölçülmedi"

        if run.get("discovery_complete") and processed >= total and retry_pending == 0:
            self._run_rate_samples.pop(run_id, None)
            vs = self.engine.vector_store
            v_sum = cat.get_vector_verification_summary(
                expected_model=getattr(self.engine.ollama, "embedding_model", None),
                expected_digest=getattr(self.engine.ollama, "expected_model_digest", None),
                qdrant_enabled=bool(vs and vs.enabled),
                qdrant_points=vs.total_points() if (vs and vs.enabled) else 0,
                qdrant_model=vs.collection_embedding_model() if (vs and vs.enabled) else None,
                qdrant_dim=vs.collection_dim() if (vs and vs.enabled) else None,
                qdrant_digest=vs.collection_model_digest() if (vs and vs.enabled) else None,
            )
            if discovery_failed > 0:
                patch["status"] = "completed_with_errors"
                patch["current_stage"] = "partial_access"
                patch["eta_note"] = f"Eksik tarama ({discovery_failed} klasör/dosya erişim hatası; mevcut envanter korundu)"
            elif v_sum.get("status_code") == "activation_pending":
                patch["status"] = "completed_with_errors"
                patch["current_stage"] = "activation_pending"
                patch["eta_note"] = "Yeni vektör sürümü Qdrant'ta etkinleştirme bekliyor"
                patch["error_message"] = "Qdrant sürüm etkinleştirmesi bekleniyor; arka planda otomatik yeniden denenecek."
            else:
                patch["status"] = "completed_with_errors" if failed > 0 else "completed"
                patch["current_stage"] = "done"
            patch["current_file"] = None
            patch["finished_at"] = now_iso
            patch["qdrant_verified"] = bool(v_sum.get("vectors_ready"))
            if run.get("run_kind") in {"initial_scan", "reconcile"}:
                sid = run.get("source_id")
                src_list = [s for s in cat.list_archive_sources(active_only=True) if (not sid or s["source_id"] == sid)]
                for src in src_list:
                    cur_stat = str(src.get("status") or "online")
                    if cur_stat == "online" and discovery_failed == 0:
                        cat.update_archive_source_state(
                            str(src["source_id"]),
                            last_scan_at=now_iso,
                            last_success_scan_at=now_iso,
                        )
                    else:
                        cat.update_archive_source_state(
                            str(src["source_id"]),
                            last_scan_at=now_iso,
                        )
        cat.update_archive_run(run_id, **patch)
        self._bump_progress()

    def _seed_archive_vectors(self, cat: CatalogModel) -> bool:
        """Restore a missing collection on the indexing worker, including after an interruption."""
        store = self.engine.vector_store
        if not store or not store.enabled:
            return False
        if self._is_cancelled():
            return False
        key = str(store.collection_name)
        saved = cat._conn.execute(
            "SELECT seed_collection FROM archive_index_control WHERE id = 1"
        ).fetchone()
        seed_pending = bool(saved and saved[0] == key)
        if not seed_pending and (
            store.collection_exists() or not cat._conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone()
        ):
            return True

        with cat.atomic(label="archive_vector_seed"):
            cat._conn.execute(
                "INSERT INTO archive_index_control (id, pause_reason, seed_collection) VALUES (1, '', ?) "
                "ON CONFLICT(id) DO UPDATE SET seed_collection = excluded.seed_collection",
                (key,),
            )
        if store.sync_from_catalog(cat, cancel_check=self._is_cancelled).get("cancelled"):
            return False
        with cat.atomic(label="archive_vector_seed"):
            cat._conn.execute("UPDATE archive_index_control SET seed_collection = '' WHERE id = 1")
        return True

    def _worker_loop(self) -> None:
        cat, should_close = self._new_catalog()
        last_vec_cleanup_at = 0.0
        seed_checked = not self.indexing_schedule
        next_seed_check = 0.0
        next_ingest_at = 0.0
        try:
            while not (self._stop_event.is_set() or self._stop_requested):
                if self._is_pause_requested() or self._pausing:
                    with self._state_lock:
                        if not self._active_job_info and not any(t.is_alive() for t in self._scan_threads.values()):
                            if self._pausing or self._paused or self._is_pause_requested():
                                self._pausing = False
                                self._paused = True
                                self._worker_status = "paused"
                    self._wake_event.wait(timeout=0.2)
                    self._wake_event.clear()
                    continue
                if self._foreground_search_active() or (
                    self._daytime_limited() and time.monotonic() < next_ingest_at
                ):
                    self._stop_event.wait(0.2)
                    continue
                try:
                    if not seed_checked and time.monotonic() >= next_seed_check:
                        next_seed_check = time.monotonic() + 15.0
                        seed_checked = self._seed_archive_vectors(cat)
                        if self._is_cancelled():
                            continue
                    self._promote_stable_items(cat)
                    if self._stop_event.is_set() or self._stop_requested or self._is_pause_requested():
                        continue
                    item = self._next_ready_queue_item(cat)
                    if item is not None:
                        if self._foreground_search_active():
                            continue
                        started_at = time.monotonic()
                        self._process_one_item(cat, item)
                        finished_at = time.monotonic()
                        next_ingest_at = finished_at + min(30.0, max(5.0, finished_at - started_at))
                        continue
                    if self._stop_event.is_set() or self._stop_requested or self._is_pause_requested():
                        continue
                    now_mono = time.monotonic()
                    if (now_mono - last_vec_cleanup_at) >= 0.35:
                        cleanup_res = self._run_vector_cleanup_pass(cat, due_only=True)
                        last_vec_cleanup_at = time.monotonic()
                        if cleanup_res.get("activated") or cleanup_res.get("cleaned"):
                            continue
                except Exception as exc:
                    self._worker_error = str(exc)
                    logger.debug("Ingest worker cycle error: %s", exc)
                if self._stop_event.is_set() or self._stop_requested:
                    break
                self._wake_event.wait(timeout=0.2)
                self._wake_event.clear()
        finally:
            if should_close:
                cat.close()
            self._maybe_finalize_stop(exiting_self=True)

    def process_pending_once(self, *, max_items: int = 100) -> int:
        """Testler ve senkron çağıranlar için bekleyen kararlı öğeleri tek geçişte işler."""
        cat, should_close = self._new_catalog()
        processed = 0
        try:
            self._promote_stable_items(cat)
            while processed < max_items:
                item = self._next_ready_queue_item(cat)
                if item is None:
                    break
                self._process_one_item(cat, item)
                processed += 1
            return processed
        finally:
            if should_close:
                cat.close()

    # -----------------------------------------------------------------------
    # Arka Plan Tarama (Discovery -> Worker), Duraklatma/Devam ve Uzlaştırma
    # -----------------------------------------------------------------------

    def _start_discovery_worker(
        self,
        run_id: str,
        roots: list[Path],
        run_kind: str,
        *,
        wait_for_discovery: bool = False,
    ) -> dict[str, Any]:
        discovery_done_evt = threading.Event()

        def _discover() -> None:
            cat, should_close = self._new_catalog()
            protected = self._protected_paths()
            discovered_paths: list[tuple[str, str, _FileObservation]] = []
            all_walk_errors: list[dict[str, str]] = []
            offline_errors: list[dict[str, str]] = []
            seen: set[str] = set()
            try:
                disc_run_meta = cat.update_archive_run(
                    run_id,
                    status="discovering",
                    current_stage="discovery",
                    finished_at=None,
                ) or (cat.get_archive_run(run_id) or {})
                self._bump_progress()
                last_walk_emit = [0.0]
                for rt in roots:
                    if self._is_cancelled():
                        break
                    sid = cat.resolve_source_id_for_path(rt) or "default"
                    online, err = self._is_source_online(str(rt))
                    if not online:
                        cat.update_archive_source_state(sid, status="offline", last_error=err)
                        offline_errors.append({
                            "source_id": sid,
                            "path": str(rt),
                            "stage": "discovery",
                            "error": err or "Kaynak çevrimdışı",
                        })
                        continue

                    base_count = len(seen)

                    def _on_walk_progress(walked_count: int, res_fp: str) -> None:
                        now_m = time.monotonic()
                        if walked_count == 1 or walked_count % 10 == 0 or (now_m - last_walk_emit[0]) >= 0.25:
                            last_walk_emit[0] = now_m
                            disc_count = base_count + walked_count
                            active_el, _, _ = compute_run_active_timing(disc_run_meta)
                            disc_spd = round(disc_count / max(0.05, float(active_el or 0.05)), 2)
                            cat.update_archive_run(
                                run_id,
                                discovered_files=disc_count,
                                current_file=Path(res_fp).name,
                                current_stage="discovery",
                                speed_files_per_sec=disc_spd,
                                eta_note="Klasörler taranıyor (hız ölçülüyor)",
                            )
                            self._bump_progress()

                    files_map, root_walk_errors, _ = self._walk_root_safely(
                        rt,
                        protected=protected,
                        on_progress=_on_walk_progress,
                        cancel_check=self._is_cancelled,
                    )
                    if self._is_cancelled():
                        break
                    if root_walk_errors:
                        err_summary = f"Kısmi klasör/dosya erişim hatası ({len(root_walk_errors)} hata): {root_walk_errors[0]['path']} - {root_walk_errors[0]['error']}"
                        cat.update_archive_source_state(sid, status="partial", last_error=err_summary)
                        for we in root_walk_errors:
                            all_walk_errors.append({**we, "source_id": sid})
                    else:
                        cat.update_archive_source_state(sid, status="online", last_error=None)

                    for res_fp, observation in files_map.items():
                        if res_fp in seen:
                            continue
                        seen.add(res_fp)
                        discovered_paths.append((sid, res_fp, observation))
                        if len(discovered_paths) % 10 == 0:
                            cat.update_archive_run(run_id, discovered_files=len(discovered_paths))
                            self._bump_progress()

                if self._stop_event.is_set() or self._stop_requested:
                    cat.update_archive_run(
                        run_id,
                        status="interrupted",
                        current_stage="stopping",
                        error_message="Kapatma istendiği için keşif durduruldu; yeniden başlatmada toparlanacak.",
                        finished_at=datetime.now(timezone.utc).isoformat(),
                    )
                    self._bump_progress()
                    return

                if self._is_pause_requested():
                    cat.update_archive_run(
                        run_id,
                        status="paused",
                        discovery_complete=0,
                        current_stage="paused",
                        current_file=None,
                        eta_measured=False,
                        eta_seconds=None,
                        eta_note=self._pause_note(),
                        summary_json=self._paused_summary_json(cat, run_id, disc_run_meta),
                        finished_at=None,
                    )
                    self._bump_progress()
                    return

                for we in [*offline_errors, *all_walk_errors]:
                    cat.upsert_archive_run_file(
                        run_id=run_id,
                        file_path=str(we["path"]),
                        source_id=str(we.get("source_id") or "default"),
                        outcome="failed",
                        stage="discovery",
                        health_status="access_denied",
                        error_message=str(we["error"]),
                        wait_reason="Klasör veya dosya erişim hatası; bu kapsamdaki önceki kayıtlar korundu.",
                    )

                total = len(discovered_paths)
                if total > 0:
                    cat.update_archive_run(
                        run_id,
                        total_files=total,
                        discovered_files=total,
                        current_stage="queuing",
                    )
                    self._bump_progress()
                # The worker can start while discovery is still inserting the queue rows.
                discovered_paths.sort(key=lambda row: max(row[2].modified_ns, row[2].created_ns), reverse=True)
                last_q_emit = [time.monotonic()]
                for idx, (sid, fpath, observation) in enumerate(discovered_paths, start=1):
                    if self._is_cancelled():
                        break
                    cat.upsert_archive_run_file(
                        run_id=run_id,
                        file_path=fpath,
                        source_id=sid,
                        outcome="pending",
                        stage="queued",
                    )
                    cat.enqueue_ingestion_item(
                        source_id=sid,
                        file_path=fpath,
                        event_type="scan",
                        reason=run_kind,
                        wait_reason="Tarama kuyruğunda bekliyor.",
                        status="pending",
                        stage="queued",
                        observed_size=observation.size,
                        observed_mtime_ns=observation.modified_ns,
                        observed_created_ns=observation.created_ns,
                        run_id=run_id,
                    )
                    now_m = time.monotonic()
                    if idx == 1 or idx % 25 == 0 or (now_m - last_q_emit[0]) >= 0.25:
                        last_q_emit[0] = now_m
                        active_el, _, _ = compute_run_active_timing(disc_run_meta)
                        q_spd = round(idx / max(0.05, float(active_el or 0.05)), 2)
                        cat.update_archive_run(
                            run_id,
                            current_stage="queuing",
                            current_file=f"({idx}/{total}) {Path(fpath).name}",
                            speed_files_per_sec=q_spd,
                            eta_note=f"Kuyruğa alınıyor ({idx}/{total})",
                        )
                        self._bump_progress()

                if self._stop_event.is_set() or self._stop_requested:
                    cat.update_archive_run(
                        run_id,
                        status="interrupted",
                        current_stage="stopping",
                        error_message="Kapatma istendiği için kuyruklama durduruldu; yeniden başlatmada toparlanacak.",
                        finished_at=datetime.now(timezone.utc).isoformat(),
                    )
                    self._bump_progress()
                    return

                if self._is_pause_requested():
                    cat.update_archive_run(
                        run_id,
                        status="paused",
                        discovery_complete=0,
                        current_stage="paused",
                        current_file=None,
                        eta_measured=False,
                        eta_seconds=None,
                        eta_note=self._pause_note(),
                        summary_json=self._paused_summary_json(cat, run_id, disc_run_meta),
                        finished_at=None,
                    )
                    self._bump_progress()
                    return

                now_dt = datetime.now(timezone.utc)
                now_iso = now_dt.isoformat()
                has_discovery_errors = bool(all_walk_errors or offline_errors)
                if total == 0:
                    if has_discovery_errors:
                        err_cnt = len(all_walk_errors) + len(offline_errors)
                        first_err = (all_walk_errors or offline_errors)[0]["error"]
                        cat.recalculate_archive_run_counters(run_id)
                        cat.update_archive_run(
                            run_id,
                            status="completed_with_errors",
                            discovery_complete=1,
                            discovered_files=0,
                            current_stage="partial_access",
                            eta_measured=False,
                            eta_note=f"Eksik tarama ({err_cnt} erişim hatası; önceki envanter korundu)",
                            error_message=first_err,
                            finished_at=now_iso,
                        )
                        for rt in roots:
                            sid = cat.resolve_source_id_for_path(rt)
                            if sid:
                                cat.update_archive_source_state(sid, last_scan_at=now_iso)
                    else:
                        cat.update_archive_run(
                            run_id,
                            status="completed",
                            discovery_complete=1,
                            discovered_files=0,
                            total_files=0,
                            processed_files=0,
                            current_stage="done",
                            eta_measured=False,
                            eta_note="Tarama tamamlandı (0 dosya)",
                            finished_at=now_iso,
                        )
                        for rt in roots:
                            sid = cat.resolve_source_id_for_path(rt)
                            if sid:
                                cat.update_archive_source_state(sid, last_scan_at=now_iso, last_success_scan_at=now_iso)
                    self._bump_progress()
                else:
                    cur_run_disc = cat.get_archive_run(run_id) or disc_run_meta
                    _, _, eff_paused_now = compute_run_active_timing(cur_run_disc, now_dt=now_dt)
                    is_paused_now = self._is_pause_requested()
                    timing_updates: dict[str, Any] = {
                        "processing_started_at": now_iso,
                        "paused_before_proc_sec": round(eff_paused_now, 3),
                    }
                    if is_paused_now:
                        timing_updates["paused_since"] = now_iso
                    run_patch: dict[str, Any] = {
                        "status": "paused" if is_paused_now else "running",
                        "discovery_complete": 1,
                        "discovered_files": total,
                        "current_stage": "paused" if is_paused_now else "queued",
                        "speed_files_per_sec": None,
                        "eta_seconds": None,
                        "eta_measured": False,
                        "eta_note": self._pause_note() if is_paused_now else "İşlem hızı ölçülüyor…",
                        "summary_json": self._merge_run_timing(cur_run_disc, **timing_updates),
                    }
                    if has_discovery_errors:
                        run_patch["error_message"] = (all_walk_errors or offline_errors)[0]["error"]
                    cat.update_archive_run(run_id, **run_patch)
                    cat.recalculate_archive_run_counters(run_id)
                    self._bump_progress()
                    self._wake_event.set()
            except OperationPausedError:
                if self._stop_event.is_set() or self._stop_requested:
                    cat.update_archive_run(
                        run_id,
                        status="interrupted",
                        current_stage="stopping",
                        error_message="Kapatma istendiği için keşif durduruldu; yeniden başlatmada toparlanacak.",
                        finished_at=datetime.now(timezone.utc).isoformat(),
                    )
                else:
                    cat.update_archive_run(
                        run_id,
                        status="paused",
                        discovery_complete=0,
                        current_stage="paused",
                        current_file=None,
                        eta_measured=False,
                        eta_seconds=None,
                        eta_note=self._pause_note(),
                        summary_json=self._paused_summary_json(cat, run_id),
                        finished_at=None,
                    )
                self._bump_progress()
            except Exception as exc:
                cat.update_archive_run(
                    run_id,
                    status="failed",
                    current_stage="error",
                    error_message=str(exc),
                    finished_at=datetime.now(timezone.utc).isoformat(),
                )
                self._bump_progress()
            finally:
                with self._state_lock:
                    cur = threading.current_thread()
                    if self._scan_threads.get(run_id) is cur:
                        self._scan_threads.pop(run_id, None)
                    other_scans = any(
                        t.is_alive() and t is not cur for t in self._scan_threads.values()
                    )
                    if self._pausing and self._active_job_info is None and not other_scans:
                        self._pausing = False
                        self._paused = True
                        self._worker_status = "paused"
                discovery_done_evt.set()
                if should_close:
                    cat.close()
                self._bump_progress()
                self._maybe_finalize_stop(exiting_self=True)

        t = threading.Thread(target=_discover, name=f"iz-scan-{run_id}", daemon=True)
        with self._state_lock:
            self._scan_threads[run_id] = t
        t.start()
        if wait_for_discovery:
            discovery_done_evt.wait(timeout=15.0)
        return self.engine.catalog.get_archive_run(run_id) or {"run_id": run_id}

    def pause(self, *, wait: bool = True, timeout: float = 2.5) -> dict[str, Any]:
        with self._index_control_lock:
            return self._pause(wait=wait, timeout=timeout, reason="manual")

    def _pause(self, *, wait: bool, timeout: float, reason: str) -> dict[str, Any]:
        """Devam eden arşiv tarama/vektörleme işlemlerini güvenli bir kesme noktasında duraklatır."""
        if self._stop_requested or self._stop_event.is_set():
            return self.get_worker_state()

        with self._state_lock:
            self._pause_event.set()
            self._paused = True
            self._scan_threads = {rid: t for rid, t in self._scan_threads.items() if t.is_alive()}
            has_active = bool(self._active_job_info is not None or self._scan_threads)
            self._pausing = has_active
            self._worker_status = "pausing" if has_active else "paused"
        self._wake_event.set()
        self._bump_progress()

        if wait and has_active:
            deadline = time.monotonic() + max(0.0, float(timeout))
            while time.monotonic() < deadline:
                with self._state_lock:
                    self._scan_threads = {rid: t for rid, t in self._scan_threads.items() if t.is_alive()}
                    still_busy = bool(self._active_job_info is not None or self._scan_threads)
                if not still_busy:
                    break
                time.sleep(0.02)

        cat, should_close = self._new_catalog()
        try:
            self._record_pause_reason(cat, reason)
            with self._state_lock:
                self._scan_threads = {rid: t for rid, t in self._scan_threads.items() if t.is_alive()}
                still_busy = bool(self._active_job_info is not None or self._scan_threads)
                if not still_busy:
                    self._pausing = False
                    self._paused = True
                    self._worker_status = "paused"

            active_runs = cat._conn.execute(
                "SELECT run_id FROM archive_runs WHERE status IN ('discovering', 'running')"
            ).fetchall()
            now_iso = datetime.now(timezone.utc).isoformat()
            for ar in active_runs:
                rid = str(ar["run_id"])
                active_job_here = bool(
                    self._active_job_info and str(self._active_job_info.get("run_id") or "") == rid
                )
                scan_alive_here = bool(self._scan_threads.get(rid) and self._scan_threads[rid].is_alive())
                if active_job_here or scan_alive_here:
                    continue
                cat._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET status = 'pending', stage = 'queued',
                        wait_reason = 'Kullanıcı tarafından duraklatıldı; devam ettirildiğinde kaldığı yerden sürecek.',
                        started_at = NULL, updated_at = ?
                    WHERE run_id = ? AND status = 'processing'
                    """,
                    (now_iso, rid),
                )
                cat._conn.execute(
                    """
                    UPDATE archive_run_files
                    SET outcome = 'pending', stage = 'queued',
                        wait_reason = 'Kullanıcı tarafından duraklatıldı.', updated_at = ?
                    WHERE run_id = ? AND outcome = 'processing'
                    """,
                    (now_iso, rid),
                )
                cat._conn.commit()
                cat.recalculate_archive_run_counters(rid)
                self._run_rate_samples.pop(rid, None)
                cat.update_archive_run(
                    rid,
                    status="paused",
                    current_stage="paused",
                    current_file=None,
                    eta_measured=False,
                    eta_seconds=None,
                    eta_note=self._pause_note(),
                    summary_json=self._paused_summary_json(cat, rid),
                    finished_at=None,
                )
            self._bump_progress()
            return self.get_worker_state()
        finally:
            if should_close:
                cat.close()

    def resume(self) -> dict[str, Any]:
        with self._index_control_lock:
            if not self._index_window()[0]:
                if not self.is_running:
                    st = self.start(run_startup_reconcile=False)
                    if st.get("lock_conflict") or not self.is_running:
                        raise WorkerLockConflictError(
                            st.get("last_error") or "Arşiv işçisi başlatılamadı.", worker_state=st
                        )
                result = self._pause(wait=False, timeout=0, reason="schedule")
                return {**result, "message": self._pause_note()}
            return self._resume()

    def _resume(self) -> dict[str, Any]:
        """Duraklatılmış arşiv tarama/vektörleme işlemlerini kaldığı yerden devam ettirir."""
        if self._stop_requested or self._stop_event.is_set() or self._worker_status == "stopping":
            raise WorkerLockConflictError(
                "Arşiv işçisi kapanıyor; devam ettirme işlemi başlatılamaz.",
                worker_state=self.get_worker_state(),
            )
        if not self.is_running:
            st = self.start(run_startup_reconcile=False)
            if st.get("lock_conflict") or not self.is_running:
                raise WorkerLockConflictError(
                    st.get("last_error")
                    or "Başka bir süreç arşiv işçisi kilidini tutuyor; devam ettirme başlatılamaz.",
                    worker_state=st,
                )

        if not self._index_window()[0]:
            result = self._pause(wait=False, timeout=0, reason="schedule")
            return {**result, "message": self._pause_note()}

        pending_discovery: list[tuple[str, list[Path], str]] = []
        cat, should_close = self._new_catalog()
        resumed_runs: list[str] = []
        try:
            paused_rows = cat._conn.execute(
                "SELECT run_id, run_kind, discovery_complete, roots_json, summary_json FROM archive_runs WHERE status = 'paused' ORDER BY started_at"
            ).fetchall()
            now_dt = datetime.now(timezone.utc)
            now_iso = now_dt.isoformat()
            for pr in paused_rows:
                rid = str(pr["run_id"])
                rkind = str(pr["run_kind"] or "initial_scan")
                resumed_runs.append(rid)
                self._run_rate_samples.pop(rid, None)
                resumed_summary = self._resumed_summary_json(dict(pr), now_dt=now_dt)
                if not int(pr["discovery_complete"] or 0):
                    try:
                        roots = [Path(rp).expanduser().resolve() for rp in json.loads(pr["roots_json"] or "[]")]
                    except Exception:
                        roots = []
                    if not roots:
                        roots = [Path(s["root_path"]) for s in self.sync_allowed_roots_to_sources(cat)]
                    cat.update_archive_run(
                        rid,
                        status="discovering",
                        current_stage="discovery",
                        eta_note="Yeniden keşfediliyor...",
                        summary_json=resumed_summary,
                        finished_at=None,
                    )
                    pending_discovery.append((rid, roots, rkind))
                else:
                    cat._conn.execute(
                        """
                        UPDATE archive_ingestion_queue
                        SET status = 'pending', stage = 'queued',
                            wait_reason = 'Kaldığı yerden devam ediliyor.',
                            started_at = NULL, updated_at = ?
                        WHERE run_id = ? AND status = 'processing'
                        """,
                        (now_iso, rid),
                    )
                    unresolved_files = cat._conn.execute(
                        """
                        SELECT file_path, source_id FROM archive_run_files
                        WHERE run_id = ? AND outcome IN ('pending', 'retry_queued', 'processing')
                        """,
                        (rid,),
                    ).fetchall()
                    for uf in unresolved_files:
                        fpath = str(uf["file_path"])
                        sid = str(uf["source_id"] or cat.resolve_source_id_for_path(fpath) or "default")
                        existing_q = cat._conn.execute(
                            """
                            SELECT id, status FROM archive_ingestion_queue
                            WHERE run_id = ? AND file_path = ?
                              AND status IN ('waiting_stable', 'pending', 'retry_wait', 'processing')
                            LIMIT 1
                            """,
                            (rid, fpath),
                        ).fetchone()
                        if existing_q is None:
                            try:
                                observation = _observe_file(Path(fpath))
                            except OSError:
                                observation = _UNKNOWN_FILE
                            cat.enqueue_ingestion_item(
                                source_id=sid,
                                file_path=fpath,
                                event_type="scan",
                                reason=rkind,
                                wait_reason="Kaldığı yerden devam etmek üzere kuyruğa alındı.",
                                status="pending",
                                stage="queued",
                                observed_size=observation.size,
                                observed_mtime_ns=observation.modified_ns,
                                observed_created_ns=observation.created_ns,
                                run_id=rid,
                            )
                        cat.upsert_archive_run_file(
                            run_id=rid,
                            file_path=fpath,
                            source_id=sid,
                            outcome="pending",
                            stage="queued",
                            wait_reason="Kaldığı yerden devam etmek üzere sırada.",
                        )
                    cat._conn.commit()
                    cat.update_archive_run(
                        rid,
                        status="running",
                        current_stage="queued",
                        eta_note="Devam ediliyor",
                        summary_json=resumed_summary,
                        finished_at=None,
                    )
                    self._maybe_finalize_run(cat, rid)
            self._record_pause_reason(cat, "")
            with self._state_lock:
                self._pause_event.clear()
                self._paused = False
                self._pausing = False
                self._worker_status = "running"
            for rid, roots, rkind in pending_discovery:
                self._start_discovery_worker(rid, roots, rkind, wait_for_discovery=False)
            if self.indexing_schedule:
                self._last_reconcile_at = 0.0
            self._wake_event.set()
            self._bump_progress()
            return {**self.get_worker_state(), "resumed_runs": resumed_runs}
        finally:
            if should_close:
                cat.close()

    def start_background_scan(
        self,
        directories: Optional[list[str | Path]] = None,
        *,
        run_kind: str = "initial_scan",
        wait_for_discovery: bool = False,
    ) -> dict[str, Any]:
        with self._index_control_lock:
            return self._start_background_scan(
                directories, run_kind=run_kind, wait_for_discovery=wait_for_discovery
            )

    def _start_background_scan(
        self, directories: Optional[list[str | Path]], *, run_kind: str, wait_for_discovery: bool
    ) -> dict[str, Any]:
        if run_kind not in RUN_KIND_LABELS:
            run_kind = "initial_scan"
        if self._stop_requested or self._stop_event.is_set() or self._worker_status == "stopping":
            raise WorkerLockConflictError(
                "Arşiv işçisi kapanıyor; yeni tarama veya indeksleme işi kabul edilmiyor.",
                worker_state=self.get_worker_state(),
            )
        if not self.is_running:
            st = self.start(run_startup_reconcile=False)
            if st.get("lock_conflict") or not self.is_running:
                raise WorkerLockConflictError(
                    st.get("last_error")
                    or "Başka bir süreç arşiv işçisi kilidini tutuyor; yeni tarama başlatılamaz.",
                    worker_state=st,
                )

        if self.indexing_schedule:
            self._apply_index_schedule()
        defer = self.indexing_schedule and self._is_pause_requested()
        with self._state_lock:
            if not defer:
                self._pause_event.clear()
                self._paused = False
                self._pausing = False
                self._worker_status = "running"

        if not directories:
            roots = [Path(s["root_path"]) for s in self.sync_allowed_roots_to_sources(self.engine.catalog)]
        else:
            roots = [Path(d).expanduser().resolve() for d in directories]
        for r in roots:
            if not self.engine.security_policy.is_path_allowed(r):
                raise PermissionError(f"Güvenlik politikası ihlali: '{r}' izin verilen kökler dışında.")

        self.ensure_roots_registered(roots)

        prof = getattr(self.engine, "runtime_profile", {}) or {}
        vs = getattr(self.engine, "vector_store", None)
        run = self.engine.catalog.create_archive_run(
            run_kind=run_kind,
            source_id=self.engine.catalog.resolve_source_id_for_path(roots[0]) if len(roots) == 1 else None,
            roots=[str(r) for r in roots],
            vector_profile_name=prof.get("profile_name"),
            vector_model=getattr(self.engine.ollama, "embedding_model", None),
            vector_dim=vs.collection_dim() if (vs and vs.enabled and not defer) else None,
            vector_digest=getattr(self.engine.ollama, "expected_model_digest", None),
            status="paused" if defer else "discovering",
        )
        run_id = str(run["run_id"])
        self._bump_progress()
        if defer:
            cat = self.engine.catalog
            return cat.update_archive_run(
                run_id, current_stage="paused", eta_note=self._pause_note(),
                summary_json=self._paused_summary_json(cat, run_id, run),
            ) or run
        return self._start_discovery_worker(
            run_id,
            roots,
            run_kind,
            wait_for_discovery=wait_for_discovery,
        )

    def reconcile_sources(
        self,
        *,
        source_id: Optional[str] = None,
        catalog: Optional[CatalogModel] = None,
        create_run: bool = True,
    ) -> dict[str, Any]:
        """Çevrimiçi kaynaklardaki eksik/değişen/silinen dosyaları uzlaştırır; çevrimdışı veya kısmi hatalı kapsamlara asla dokunmaz."""
        if not self._index_window()[0]:
            return {"run_id": None, "queued_files": [], "deferred": True, "message": self._pause_note()}
        cat = catalog or self.engine.catalog
        temp_lock_acquired = False
        if catalog is not None and (self._stop_requested or self._stop_event.is_set()):
            return {
                "run_id": None,
                "sources_checked": 0,
                "offline_sources": [],
                "partial_sources": [],
                "reconnected_sources": [],
                "walk_errors": [],
                "queued_files": [],
                "deleted_files": [],
                "unchanged_verified": 0,
                "skipped_stopping": True,
            }
        if catalog is None:
            if self._stop_requested or self._stop_event.is_set():
                raise WorkerLockConflictError(
                    "Arşiv işçisi kapanıyor; uzlaştırma başlatılamaz.",
                    worker_state=self.get_worker_state(),
                )
            if self._os_lock_handle is None and str(getattr(cat, "db_path", ":memory:")) != ":memory:":
                acquired, lock_err = self._acquire_worker_os_lock()
                if not acquired:
                    raise WorkerLockConflictError(
                        lock_err or "Başka bir arşiv alım işçisi kilidi elinde tutuyor.",
                        worker_state={**self.get_worker_state(), "lock_conflict": True, "status": "conflict"},
                    )
                temp_lock_acquired = True

        try:
            self._run_vector_cleanup_pass(cat)
            prev_statuses = {
                str(s["source_id"]): str(s.get("status") or "online")
                for s in cat.list_archive_sources(active_only=True)
            }
            self.sync_allowed_roots_to_sources(cat)
            sources = cat.list_archive_sources(active_only=True)
            if source_id:
                sources = [s for s in sources if s["source_id"] == source_id]
            protected = self._protected_paths()
            vs = getattr(self.engine, "vector_store", None)
            expected_model = getattr(self.engine.ollama, "embedding_model", None)

            run_id: Optional[str] = None
            if create_run:
                run = cat.create_archive_run(
                    run_kind="reconcile",
                    source_id=source_id,
                    roots=[str(s["root_path"]) for s in sources],
                    vector_model=expected_model,
                    status="running",
                )
                created_run_id = str(run["run_id"])
                run_id = created_run_id
                cat.update_archive_run(created_run_id, current_stage="reconcile")

            report: dict[str, Any] = {
                "run_id": run_id,
                "sources_checked": 0,
                "offline_sources": [],
                "partial_sources": [],
                "reconnected_sources": [],
                "walk_errors": [],
                "queued_files": [],
                "deleted_files": [],
                "unchanged_verified": 0,
            }

            deferred_sources = {str(src["source_id"]) for src in sources}

            def defer_reconcile() -> bool:
                return not self._index_window()[0] or (not create_run and self._foreground_search_active())

            def defer_report() -> dict[str, Any]:
                if not create_run:
                    self._reconcile_needed_sources.update(deferred_sources)
                if run_id:
                    cat.update_archive_run(
                        run_id, status="paused", current_stage="paused", eta_note=self._pause_note(),
                        summary_json=self._paused_summary_json(cat, run_id),
                    )
                report.update(deferred=True, message=self._pause_note())
                return report

            all_docs = cat.get_all_documents()
            for src in sources:
                if defer_reconcile():
                    return defer_report()
                sid = str(src["source_id"])
                root = str(src["root_path"])
                prev_status = prev_statuses.get(sid, str(src.get("status") or "online"))
                report["sources_checked"] += 1
                online, err = self._is_source_online(root)
                if not online:
                    cat.update_archive_source_state(sid, status="offline", last_error=err)
                    report["offline_sources"].append({"source_id": sid, "root_path": root, "reason": err})
                    if run_id:
                        cat.upsert_archive_run_file(
                            run_id=run_id,
                            file_path=root,
                            source_id=sid,
                            outcome="failed",
                            stage="discovery",
                            health_status="access_denied",
                            error_message=err or "Kaynak çevrimdışı",
                            wait_reason="Kaynak çevrimdışı; önceki envanter korundu.",
                        )
                    deferred_sources.discard(sid)
                    continue

                if prev_status == "offline":
                    report["reconnected_sources"].append(sid)

                disk_files, walk_errors, walk_verified = self._walk_root_safely(
                    root, protected=protected, cancel_check=defer_reconcile
                )
                if defer_reconcile():
                    return defer_report()
                error_scopes = self._error_scopes_from_walk_errors(walk_errors)

                if not walk_verified:
                    err_summary = f"Kısmi klasör/dosya erişim hatası ({len(walk_errors)} hata): {walk_errors[0]['path']} - {walk_errors[0]['error']}"
                    cat.update_archive_source_state(sid, status="partial", last_error=err_summary)
                    report["partial_sources"].append({
                        "source_id": sid,
                        "root_path": root,
                        "errors": walk_errors,
                    })
                    for we in walk_errors:
                        report["walk_errors"].append({**we, "source_id": sid})
                        if run_id:
                            cat.upsert_archive_run_file(
                                run_id=run_id,
                                file_path=str(we["path"]),
                                source_id=sid,
                                outcome="failed",
                                stage="discovery",
                                health_status="access_denied",
                                error_message=str(we["error"]),
                                wait_reason="Alt klasör veya dosya erişim hatası; etkilenen kapsamdaki katalog ve vektör kayıtları korundu.",
                            )
                else:
                    cat.update_archive_source_state(sid, status="online", last_error=None)

                merged_snap = dict(disk_files)
                prev_snap = self._poll_snapshots.get(sid)
                if walk_errors and prev_snap:
                    for old_p, old_sig in prev_snap.items():
                        if old_p not in merged_snap and self._is_path_in_error_scopes(old_p, error_scopes):
                            merged_snap[old_p] = old_sig
                self._poll_snapshots[sid] = merged_snap

                root_p = Path(root).resolve()
                source_docs: dict[str, dict[str, Any]] = {}
                for doc in all_docs:
                    doc_sid = doc.get("source_id")
                    dp_res = Path(str(doc["file_path"]))
                    try:
                        dp_res = dp_res.resolve()
                        in_root = dp_res == root_p or dp_res.is_relative_to(root_p)
                    except Exception:
                        in_root = False
                    if doc_sid == sid or (doc_sid is None and in_root):
                        source_docs[str(dp_res)] = doc

                source_docs_norm = {os.path.normcase(k): v for k, v in source_docs.items()}
                disk_files_norm = {os.path.normcase(k) for k in disk_files}

                for fpath, (fsize, fmtime, fcreated) in disk_files.items():
                    if defer_reconcile():
                        return defer_report()
                    doc = source_docs.get(fpath) or source_docs_norm.get(os.path.normcase(fpath))
                    needs_ingest = False
                    reason = "reconcile"
                    if doc is None:
                        needs_ingest = True
                        reason = "reconcile_new"
                    else:
                        # Dosya değişmiş mi? (float/ns yuvarlama farklarına karşı toleranslı karşılaştır)
                        doc_mtime_raw = str(doc.get("modified_at") or "").strip()
                        mtime_changed = False
                        if not doc_mtime_raw:
                            mtime_changed = True
                        else:
                            try:
                                doc_dt = datetime.fromisoformat(doc_mtime_raw)
                                if doc_dt.tzinfo is None:
                                    doc_dt = doc_dt.replace(tzinfo=timezone.utc)
                                disk_dt = datetime.fromtimestamp(fmtime / 1e9, tz=timezone.utc)
                                if abs((disk_dt - doc_dt).total_seconds()) > 0.05:
                                    mtime_changed = True
                            except Exception:
                                mtime_changed = True
                        if int(doc.get("size_bytes") or 0) != fsize or mtime_changed:
                            needs_ingest = True
                            reason = "reconcile_modified"
                        elif int(doc.get("is_indexed") or 0) == 1:
                            vstat = str(doc.get("vector_status") or "unmeasured")
                            vmodel = doc.get("vector_model")
                            model_ok = (
                                True
                                if not (expected_model and vmodel)
                                else OllamaModel.embedding_models_match(expected_model, str(vmodel))
                            )
                            if vstat in {"pending", "failed", "partial", "stale", "hash_fallback"} or not model_ok:
                                needs_ingest = True
                                reason = "reconcile_vector_sync"
                    if needs_ingest:
                        if not self.engine.security_policy.is_path_allowed(fpath):
                            continue
                        cat.enqueue_ingestion_item(
                            source_id=sid,
                            file_path=fpath,
                            event_type="reconcile",
                            reason=reason,
                            wait_reason="Uzlaştırma ile değişiklik tespit edildi; sıraya alındı.",
                            status="pending",
                            stage="queued",
                            observed_size=fsize,
                            observed_mtime_ns=fmtime,
                            observed_created_ns=fcreated,
                            run_id=run_id,
                        )
                        if run_id:
                            cat.upsert_archive_run_file(
                                run_id=run_id,
                                file_path=fpath,
                                source_id=sid,
                                outcome="pending",
                                stage="queued",
                            )
                        report["queued_files"].append(fpath)
                    else:
                        report["unchanged_verified"] += 1

                # Yalnız erişim hatası kapsamı dışında kalan, gerçekten silinmiş dosyaları kaldır
                for doc_path, doc in source_docs.items():
                    if defer_reconcile():
                        return defer_report()
                    if doc_path not in disk_files and os.path.normcase(doc_path) not in disk_files_norm:
                        if not walk_verified and self._is_path_in_error_scopes(doc_path, error_scopes):
                            continue
                        did = int(doc["id"])
                        cat.remove_document(did)
                        if vs is not None and getattr(vs, "enabled", False):
                            try:
                                vs.delete_by_doc(did)
                            except Exception:
                                pass
                        report["deleted_files"].append(doc_path)

                now_iso = datetime.now(timezone.utc).isoformat()
                cat.update_archive_source_state(sid, last_reconcile_at=now_iso)
                deferred_sources.discard(sid)
                if not report["queued_files"]:
                    if walk_verified:
                        cat.update_archive_source_state(sid, last_scan_at=now_iso, last_success_scan_at=now_iso)
                    else:
                        cat.update_archive_source_state(sid, last_scan_at=now_iso)

            if run_id:
                if not report["queued_files"]:
                    now_iso = datetime.now(timezone.utc).isoformat()
                    has_errors = bool(report["walk_errors"] or report["offline_sources"])
                    if has_errors:
                        err_cnt = len(report["walk_errors"]) + len(report["offline_sources"])
                        first_err = (
                            report["walk_errors"][0]["error"]
                            if report["walk_errors"]
                            else str(report["offline_sources"][0].get("reason") or "Erişim hatası")
                        )
                        cat.recalculate_archive_run_counters(run_id)
                        cat.update_archive_run(
                            run_id,
                            status="completed_with_errors",
                            discovery_complete=1,
                            discovered_files=0,
                            current_stage="partial_access",
                            eta_note=f"Eksik uzlaştırma ({err_cnt} erişim hatası; mevcut envanter korundu)",
                            error_message=first_err,
                            finished_at=now_iso,
                        )
                    else:
                        cat.update_archive_run(
                            run_id,
                            status="completed",
                            discovery_complete=1,
                            total_files=0,
                            discovered_files=0,
                            current_stage="done",
                            eta_note="Uzlaştırma tamamlandı (yeni/değişen dosya yok)",
                            finished_at=now_iso,
                        )
                else:
                    run_patch: dict[str, Any] = {
                        "discovery_complete": 1,
                        "discovered_files": len(report["queued_files"]),
                        "current_stage": "queued",
                    }
                    if report["walk_errors"] or report["offline_sources"]:
                        run_patch["error_message"] = (
                            report["walk_errors"][0]["error"]
                            if report["walk_errors"]
                            else str(report["offline_sources"][0].get("reason") or "Erişim hatası")
                        )
                    cat.update_archive_run(run_id, **run_patch)
                    cat.recalculate_archive_run_counters(run_id)
                    self._wake_event.set()
            elif report["queued_files"]:
                self._wake_event.set()

            return report
        finally:
            if temp_lock_acquired:
                self._release_worker_os_lock()
