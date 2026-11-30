"""İstanbulzemin AI — Güvenli Embedding Profili Geçiş, Geri Dönüş (Rollback) ve Katalog Uzlaştırma Servisi.

Bu modül, bir aday veya aktif profilde (`from_profile`) kesim (cutover) sonrasında
yeni belge ekleme, çok adımlı belge güncelleme (`v1 -> v2 -> v3` veya `v1 -> v2 -> v1`),
belge silme, sohbet oturumu/mesajı, iş kuyruğu (`processing_jobs`) veya görev geçmişi
(`task_runs`, `task_steps`) yazmaları gerçekleşmişken başka bir profile (`to_profile`)
geçiş ya da geri dönüş (rollback) yapılırken veri kaybını önler.

İşlem Adımları (Düzeltme 1 ve Düzeltme 2):
1. Süreçler arası tekil geçiş kilidi (`<profile_path>.switch.lock`) alır; eşzamanlı iki geçişi engeller.
2. Kaynak ve hedef kataloglarda yazma kapısını (`<db_path>.switch.gate`) kapatır ve aktif SQLite/işçi
   yazmalarının tamamlanmasını bekler; geçiş sırasında dışarıdan gelen yazmaları bekletir veya açık
   `ProfileSwitchInProgressError` ile reddeder.
3. Kaynak (`from_profile`) ve hedef (`to_profile`) SQLite katalogları arasındaki farkları (delta)
   tam sürüm dizisi (`version_number`, `sha256`, `is_active`), iş kuyruğu, görev adımları ve sohbet
   geçmişi düzeyinde tespit eder. Bağımsız dallanma (`conflicts`) varsa aktif profili değiştirmeden durur.
4. Eksik ara ve son sürümleri (`v2`, `v3`, ...) kronolojik sırayla aktarır; `doc_id`, `version_id`,
   `section_db_id`, `chunk_id`, `section_profile_id`, `document_profile_id` ve `fact_id` eşlemelerini
   üretir; yalnızca aktif sürümü hedef model ve digest ile yeniden vektörleyip `chunks_fts` ve Qdrant'a
   yazar; pasif ara sürümleri kaynak açma ve izlenebilirlik için SQLite'ta korur.
5. `chat_messages.citations_json`, `processing_jobs` (ve analiz tabloları) ile `task_runs`/`task_steps`
   kayıtlarını yeni birincil anahtar eşlemeleriyle idempotent olarak aktarır; yarım kalan (`running`)
   iş/görevleri güvenli yeniden denenebilir (`pending`) veya kesilmiş (`cancelled`) duruma çeker.
6. `embedding-profile.json` dosyasını değiştirmeden ÖNCE hedef profilin SQLite/Qdrant yollarını,
   koleksiyonunu, model adını, vektör boyutunu, katalog/Qdrant/canlı Ollama digest uyumunu ve
   aktarılan kayıtların varlığını doğrular. Doğrulama başarısızsa kaynak profil aktif kalır.
7. Doğrulama başarılıysa `embedding-profile.json` dosyasını atomik olarak günceller, kayıtlı çalışma
   zamanı örneklerini (`MainViewModel` / `EngineModel`) hedef profile yeniden yükler ve doğrular;
   son aşamada hata olursa otomatik olarak kaynak profile geri döner.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Callable, Optional
import weakref

from models.catalog_model import CatalogModel, normalize_turkish
from models.ollama_model import OllamaModel
from models.settings_model import DEFAULT_PROFILE_PATH, _collections_match, resolve_runtime_profile
from services.vector_store_service import VectorStoreService, _format_row_text_and_title


class ProfileSwitchConflictError(RuntimeError):
    """Kaynak ve hedef katalog arasında otomatik birleştirilemeyen çatışma tespit edildiğinde fırlatılır."""


class ProfileSwitchInProgressError(RuntimeError):
    """Profil geçişi sırasında yazma kapısı kapalıyken veya eşzamanlı geçiş istendiğinde fırlatılır."""


_bypass_local = threading.local()
_RUNTIME_LISTENERS: list[weakref.ref[Any]] = []


def _row_dict(row: Any) -> dict[str, Any]:
    return {str(k): row[k] for k in row.keys()}
_LISTENERS_LOCK = threading.RLock()


@contextmanager
def _bypass_write_gate():
    prev = getattr(_bypass_local, "active", False)
    _bypass_local.active = True
    try:
        yield
    finally:
        _bypass_local.active = prev


def is_write_gate_bypassed() -> bool:
    return bool(getattr(_bypass_local, "active", False))


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return False
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True


def _clear_dead_pid_orphan_gate(gpath: Path, data: dict[str, Any]) -> bool:
    if bool(data.get("hold_on_error")):
        return False
    owner_pid = int(data.get("pid") or 0)
    if owner_pid > 0 and not _pid_is_alive(owner_pid):
        try:
            if gpath.exists():
                gpath.unlink()
        except Exception:
            pass
        return True
    return False


def register_profile_switch_listener(instance: Any) -> None:
    """Çalışma zamanı `MainViewModel` veya `EngineModel` örneklerini profil geçişi bildirimi için kaydeder."""
    with _LISTENERS_LOCK:
        alive: list[weakref.ref[Any]] = []
        already = False
        for ref in _RUNTIME_LISTENERS:
            obj = ref()
            if obj is not None:
                alive.append(ref)
                if obj is instance:
                    already = True
        if not already:
            alive.append(weakref.ref(instance))
        _RUNTIME_LISTENERS[:] = alive


def unregister_profile_switch_listener(instance: Any) -> None:
    """Kapatılan `MainViewModel` veya `EngineModel` örneğini profil geçişi bildirim listesinden çıkarır."""
    with _LISTENERS_LOCK:
        alive: list[weakref.ref[Any]] = []
        for ref in _RUNTIME_LISTENERS:
            obj = ref()
            if obj is not None and obj is not instance:
                alive.append(ref)
        _RUNTIME_LISTENERS[:] = alive


def _gate_file_for_db(db_path: Path | str) -> Optional[Path]:
    raw = str(db_path or "").strip()
    if not raw or raw == ":memory:":
        return None
    return Path(str(Path(raw).resolve()) + ".switch.gate")


def is_db_write_gated(db_path: Path | str) -> bool:
    """Verilen katalog üzerinde profil geçişi yazma kapısının kapalı olup olmadığını döner."""
    if getattr(_bypass_local, "active", False):
        return False
    gpath = _gate_file_for_db(db_path)
    if gpath is None or not gpath.exists():
        return False
    try:
        data = json.loads(gpath.read_text(encoding="utf-8"))
        if _clear_dead_pid_orphan_gate(gpath, data):
            return False
        owner_pid = int(data.get("pid") or 0)
        owner_tid = int(data.get("thread_id") or 0)
        if owner_pid == os.getpid() and owner_tid == threading.get_ident():
            return False
    except Exception:
        pass
    return True


def read_write_gate_metadata(db_path: Path | str) -> Optional[dict[str, Any]]:
    gpath = _gate_file_for_db(db_path)
    if gpath is None or not gpath.exists():
        return None
    try:
        return json.loads(gpath.read_text(encoding="utf-8"))
    except Exception:
        return {"gated": True, "gate_file": str(gpath)}


def wait_or_reject_if_write_gated(
    db_path: Path | str,
    timeout_sec: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Katalog üzerinde profil geçişi yazma kapısı aktifse bekler veya açık hata fırlatır."""
    if getattr(_bypass_local, "active", False):
        return None
    gpath = _gate_file_for_db(db_path)
    if gpath is None or not gpath.exists():
        return None

    meta = read_write_gate_metadata(db_path) or {}
    if _clear_dead_pid_orphan_gate(gpath, meta):
        return None
    owner_pid = int(meta.get("pid") or 0)
    owner_tid = int(meta.get("thread_id") or 0)
    if owner_pid == os.getpid() and owner_tid == threading.get_ident():
        return None

    if timeout_sec is None:
        env_wait = os.getenv("ISTANBULZEMIN_SWITCH_WRITE_WAIT_SEC", "").strip()
        if env_wait:
            try:
                timeout_sec = float(env_wait)
            except ValueError:
                timeout_sec = 0.0
        else:
            timeout_sec = float(meta.get("writer_wait_sec", 0.0) or 0.0)

    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    while gpath.exists():
        cur_meta = read_write_gate_metadata(db_path) or {}
        if _clear_dead_pid_orphan_gate(gpath, cur_meta):
            return None
        if cur_meta.get("hold_on_error"):
            raise ProfileSwitchInProgressError(
                f"Profil geçişi kurtarma kilidi aktif ({db_path}): {cur_meta.get('error') or 'Manuel inceleme gerekli.'}"
            )
        if time.monotonic() >= deadline:
            from_p = cur_meta.get("from_profile") or "?"
            to_p = cur_meta.get("to_profile") or "?"
            raise ProfileSwitchInProgressError(
                f"Profil geçişi devam ediyor ('{from_p}' -> '{to_p}'); "
                f"katalog yazmaya geçici olarak kapalıdır ({db_path})."
            )
        time.sleep(0.02)
    return meta


@contextmanager
def _acquire_exclusive_os_lock(lock_path: Path, non_blocking: bool = True, timeout_sec: float = 5.0):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(str(lock_path), "a+b")
    locked = False
    try:
        fh.seek(0, 2)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        deadline = time.monotonic() + max(0.0, float(timeout_sec))
        while True:
            try:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if non_blocking or time.monotonic() >= deadline:
                    raise ProfileSwitchInProgressError(
                        f"Kilit alınamadı ({lock_path}): başka bir profil geçişi veya işçi süreci çalışıyor."
                    ) from exc
                time.sleep(0.03)
        yield fh
    finally:
        if locked:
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
        fh.close()


def _check_sqlite_writable_and_drain(db_path: Path, timeout_sec: float = 5.0) -> None:
    """Hedef/kaynak SQLite kataloğunda devam eden yazma işleminin bitmesini bekler ve yazılabilirliği doğrular."""
    if not db_path.exists():
        raise FileNotFoundError(f"Katalog dosyası bulunamadı: {db_path}")
    worker_lock_path = Path(str(db_path) + ".worker.lock")
    if worker_lock_path.exists():
        with _acquire_exclusive_os_lock(worker_lock_path, non_blocking=False, timeout_sec=timeout_sec):
            pass

    conn = sqlite3.connect(str(db_path), timeout=max(0.5, float(timeout_sec)))
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.rollback()
    except sqlite3.OperationalError as exc:
        raise RuntimeError(f"Katalog üzerinde aktif yazıcı veya kilit tespit edildi ({db_path}): {exc}") from exc
    finally:
        conn.close()


@contextmanager
def _write_gate_guard(
    db_paths: list[Path],
    from_profile: str,
    to_profile: str,
    writer_wait_sec: float = 0.0,
):
    """Kaynak ve hedef kataloglar için süreçler arası yazma kapısı dosyalarını oluşturur ve yönetir."""
    unique_paths: list[Path] = []
    seen: set[str] = set()
    for p in db_paths:
        rp = p.resolve()
        key = str(rp).lower()
        if key not in seen:
            seen.add(key)
            unique_paths.append(rp)

    gate_files: list[Path] = []
    state: dict[str, Any] = {"hold_gate_open_on_exit": False, "hold_error": None}
    payload = {
        "gated": True,
        "from_profile": from_profile,
        "to_profile": to_profile,
        "pid": os.getpid(),
        "thread_id": threading.get_ident(),
        "writer_wait_sec": float(writer_wait_sec),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "hold_on_error": False,
    }
    try:
        for db_p in unique_paths:
            gf = _gate_file_for_db(db_p)
            if gf is not None:
                gf.parent.mkdir(parents=True, exist_ok=True)
                tmp_gf = gf.with_suffix(".gate.tmp")
                tmp_gf.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(str(tmp_gf), str(gf))
                gate_files.append(gf)
        yield state
    finally:
        if state.get("hold_gate_open_on_exit"):
            err_payload = {
                **payload,
                "hold_on_error": True,
                "error": str(state.get("hold_error") or "Hedef doğrulama/yükleme hatası nedeniyle yazma kapısı kapalı tutuldu."),
                "failed_at": datetime.now(timezone.utc).isoformat(),
            }
            for gf in gate_files:
                try:
                    gf.write_text(json.dumps(err_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
        else:
            for gf in gate_files:
                try:
                    if gf.exists():
                        gf.unlink()
                except Exception:
                    pass


def clear_held_write_gates(db_paths: list[Path | str]) -> int:
    """Kurtarma sonrası kapalı tutulmuş yazma kapılarını temizler."""
    removed = 0
    for p in db_paths:
        gf = _gate_file_for_db(p)
        if gf is not None and gf.exists():
            gf.unlink()
            removed += 1
    return removed


def _common_version_prefix_len(
    f_versions: list[dict[str, Any]],
    t_versions: list[dict[str, Any]],
) -> int:
    k = 0
    limit = min(len(f_versions), len(t_versions))
    while k < limit:
        fv = f_versions[k]
        tv = t_versions[k]
        if int(fv["version_number"]) != int(tv["version_number"]) or str(fv["sha256"] or "") != str(tv["sha256"] or ""):
            break
        k += 1
    return k


def inspect_catalog_divergence(
    from_catalog: CatalogModel,
    to_catalog: CatalogModel,
) -> dict[str, Any]:
    """`from_catalog` (kaynak/aktif) ile `to_catalog` (hedef) arasındaki farkları tam sürüm ve iş geçmişiyle hesaplar."""
    from_conn = from_catalog._conn
    to_conn = to_catalog._conn

    from_docs = {
        str(r["file_path"]): _row_dict(r)
        for r in from_conn.execute("SELECT * FROM documents ORDER BY id ASC").fetchall()
    }
    to_docs = {
        str(r["file_path"]): _row_dict(r)
        for r in to_conn.execute("SELECT * FROM documents ORDER BY id ASC").fetchall()
    }

    added_documents: list[dict[str, Any]] = []
    updated_documents: list[dict[str, Any]] = []
    deleted_documents: list[dict[str, Any]] = []
    restored_documents: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    for fpath, fdoc in from_docs.items():
        tdoc = to_docs.get(fpath)
        f_versions = [
            _row_dict(v)
            for v in from_conn.execute(
                "SELECT * FROM document_versions WHERE doc_id = ? ORDER BY version_number ASC, id ASC",
                (int(fdoc["id"]),),
            ).fetchall()
        ]
        if tdoc is None:
            if int(fdoc.get("is_deleted") or 0) == 0 or len(f_versions) > 0:
                added_documents.append(
                    {
                        "file_path": fpath,
                        "file_name": fdoc["file_name"],
                        "from_doc_id": int(fdoc["id"]),
                        "sha256": fdoc["sha256"],
                        "is_deleted": int(fdoc.get("is_deleted") or 0),
                        "version_count": len(f_versions),
                    }
                )
            continue

        f_del = int(fdoc.get("is_deleted") or 0)
        t_del = int(tdoc.get("is_deleted") or 0)

        t_versions = [
            _row_dict(v)
            for v in to_conn.execute(
                "SELECT * FROM document_versions WHERE doc_id = ? ORDER BY version_number ASC, id ASC",
                (int(tdoc["id"]),),
            ).fetchall()
        ]
        common_k = _common_version_prefix_len(f_versions, t_versions)
        f_extra = f_versions[common_k:]
        t_extra = t_versions[common_k:]

        f_active_ver = next((v for v in reversed(f_versions) if int(v.get("is_active") or 0) == 1), f_versions[-1] if f_versions else None)
        t_active_ver = next((v for v in reversed(t_versions) if int(v.get("is_active") or 0) == 1), t_versions[-1] if t_versions else None)
        f_active_sha = str((f_active_ver or {}).get("sha256") or fdoc.get("sha256") or "")
        t_active_sha = str((t_active_ver or {}).get("sha256") or tdoc.get("sha256") or "")
        f_active_vnum = int((f_active_ver or {}).get("version_number") or 0)
        t_active_vnum = int((t_active_ver or {}).get("version_number") or 0)

        # Her iki katalogda da ortak atadan sonra farklı sürümler üretilmişse birleştirilemez çatışmadır.
        if f_extra and t_extra:
            conflicts.append(
                {
                    "type": "divergent_document_version",
                    "file_path": fpath,
                    "from_doc_id": int(fdoc["id"]),
                    "to_doc_id": int(tdoc["id"]),
                    "common_prefix_versions": common_k,
                    "from_version_numbers": [int(v["version_number"]) for v in f_versions],
                    "to_version_numbers": [int(v["version_number"]) for v in t_versions],
                    "from_sha256": f_active_sha,
                    "to_sha256": t_active_sha,
                }
            )
            continue

        if f_del == 1 and t_del == 0:
            if t_extra:
                conflicts.append(
                    {
                        "type": "document_delete_vs_modify_conflict",
                        "file_path": fpath,
                        "from_sha256": f_active_sha,
                        "to_sha256": t_active_sha,
                    }
                )
            else:
                if f_extra:
                    updated_documents.append(
                        {
                            "file_path": fpath,
                            "file_name": fdoc["file_name"],
                            "from_doc_id": int(fdoc["id"]),
                            "to_doc_id": int(tdoc["id"]),
                            "from_sha256": f_active_sha,
                            "to_sha256": t_active_sha,
                            "missing_version_numbers": [int(v["version_number"]) for v in f_extra],
                        }
                    )
                deleted_documents.append(
                    {
                        "file_path": fpath,
                        "file_name": fdoc["file_name"],
                        "from_doc_id": int(fdoc["id"]),
                        "to_doc_id": int(tdoc["id"]),
                    }
                )
            continue

        if f_del == 0 and t_del == 1:
            if t_extra:
                conflicts.append(
                    {
                        "type": "divergent_document_version",
                        "file_path": fpath,
                        "from_doc_id": int(fdoc["id"]),
                        "to_doc_id": int(tdoc["id"]),
                        "from_sha256": f_active_sha,
                        "to_sha256": t_active_sha,
                    }
                )
                continue
            restored_documents.append(
                {
                    "file_path": fpath,
                    "file_name": fdoc["file_name"],
                    "from_doc_id": int(fdoc["id"]),
                    "to_doc_id": int(tdoc["id"]),
                    "sha256": f_active_sha,
                    "missing_version_numbers": [int(v["version_number"]) for v in f_extra],
                }
            )
            if f_extra or f_active_sha != t_active_sha or f_active_vnum != t_active_vnum:
                updated_documents.append(
                    {
                        "file_path": fpath,
                        "file_name": fdoc["file_name"],
                        "from_doc_id": int(fdoc["id"]),
                        "to_doc_id": int(tdoc["id"]),
                        "from_sha256": f_active_sha,
                        "to_sha256": t_active_sha,
                        "missing_version_numbers": [int(v["version_number"]) for v in f_extra],
                    }
                )
            continue

        # Hem f_del == 0 hem t_del == 0 (veya ikisi de 1):
        # Ara sürüm üretilmişse (v1 -> v2 -> v1 dahil) f_extra boş değildir!
        if f_extra or (not t_extra and (f_active_vnum != t_active_vnum or f_active_sha != t_active_sha)):
            updated_documents.append(
                {
                    "file_path": fpath,
                    "file_name": fdoc["file_name"],
                    "from_doc_id": int(fdoc["id"]),
                    "to_doc_id": int(tdoc["id"]),
                    "from_sha256": f_active_sha,
                    "to_sha256": t_active_sha,
                    "missing_version_numbers": [int(v["version_number"]) for v in f_extra],
                }
            )

    # Sohbet oturumları ve mesajları fark kontrolü
    from_sessions = {
        str(r["id"]): dict(r)
        for r in from_conn.execute("SELECT * FROM chat_sessions ORDER BY created_at ASC").fetchall()
    }
    to_sessions = {
        str(r["id"]): dict(r)
        for r in to_conn.execute("SELECT * FROM chat_sessions ORDER BY created_at ASC").fetchall()
    }

    added_chat_sessions: list[str] = []
    added_chat_messages: list[dict[str, Any]] = []

    for sid, fsess in from_sessions.items():
        f_msgs = [
            dict(m)
            for m in from_conn.execute(
                "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                (sid,),
            ).fetchall()
        ]
        if sid not in to_sessions:
            added_chat_sessions.append(sid)
            for m in f_msgs:
                added_chat_messages.append({"session_id": sid, "role": m["role"], "content": m["content"], "created_at": m["created_at"]})
        else:
            t_msgs = [
                dict(m)
                for m in to_conn.execute(
                    "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                    (sid,),
                ).fetchall()
            ]
            min_len = min(len(f_msgs), len(t_msgs))
            for idx in range(min_len):
                if (
                    f_msgs[idx]["role"] != t_msgs[idx]["role"]
                    or f_msgs[idx]["content"] != t_msgs[idx]["content"]
                ):
                    conflicts.append(
                        {
                            "type": "divergent_chat_history",
                            "session_id": sid,
                            "message_index": idx,
                        }
                    )
                    break
            else:
                if len(f_msgs) > len(t_msgs):
                    for m in f_msgs[len(t_msgs):]:
                        added_chat_messages.append(
                            {"session_id": sid, "role": m["role"], "content": m["content"], "created_at": m["created_at"]}
                        )

    # İş kuyruğu (processing_jobs) ve görev geçmişi (task_runs / task_steps) fark kontrolü
    from_jobs_count = int(from_conn.execute("SELECT COUNT(*) FROM processing_jobs").fetchone()[0])
    to_jobs_count = int(to_conn.execute("SELECT COUNT(*) FROM processing_jobs").fetchone()[0])
    from_job_states = {
        (str(r["file_path"]), int(r["version_number"]), str(r["job_type"]), str(r["section_id"] or "")): (
            str(r["status"]),
            int(r["attempt_count"] or 0),
        )
        for r in from_conn.execute(
            """
            SELECT j.job_type, j.status, j.attempt_count, d.file_path, v.version_number, s.section_id
            FROM processing_jobs j
            JOIN documents d ON d.id = j.doc_id
            JOIN document_versions v ON v.id = j.version_id
            LEFT JOIN sections s ON s.id = j.section_db_id
            """
        ).fetchall()
    }
    to_job_states = {
        (str(r["file_path"]), int(r["version_number"]), str(r["job_type"]), str(r["section_id"] or "")): (
            str(r["status"]),
            int(r["attempt_count"] or 0),
        )
        for r in to_conn.execute(
            """
            SELECT j.job_type, j.status, j.attempt_count, d.file_path, v.version_number, s.section_id
            FROM processing_jobs j
            JOIN documents d ON d.id = j.doc_id
            JOIN document_versions v ON v.id = j.version_id
            LEFT JOIN sections s ON s.id = j.section_db_id
            """
        ).fetchall()
    }
    jobs_diverged = False
    for jkey, fstate in from_job_states.items():
        tstate = to_job_states.get(jkey)
        if tstate is None or tstate != fstate:
            jobs_diverged = True
            break

    from_tasks = {
        str(r["task_id"]): (str(r["status"]), str(r["updated_at"]))
        for r in from_conn.execute("SELECT task_id, status, updated_at FROM task_runs").fetchall()
    }
    to_tasks = {
        str(r["task_id"]): (str(r["status"]), str(r["updated_at"]))
        for r in to_conn.execute("SELECT task_id, status, updated_at FROM task_runs").fetchall()
    }
    tasks_diverged = any(tid not in to_tasks or to_tasks[tid] != fstate for tid, fstate in from_tasks.items())

    has_changes = bool(
        added_documents
        or updated_documents
        or deleted_documents
        or restored_documents
        or added_chat_sessions
        or added_chat_messages
        or jobs_diverged
        or tasks_diverged
    )

    return {
        "has_changes": has_changes,
        "has_conflicts": len(conflicts) > 0,
        "added_documents": added_documents,
        "updated_documents": updated_documents,
        "deleted_documents": deleted_documents,
        "restored_documents": restored_documents,
        "added_chat_sessions": added_chat_sessions,
        "added_chat_messages_count": len(added_chat_messages),
        "jobs_diverged": jobs_diverged,
        "from_jobs_count": from_jobs_count,
        "to_jobs_count": to_jobs_count,
        "tasks_diverged": tasks_diverged,
        "from_tasks_count": len(from_tasks),
        "to_tasks_count": len(to_tasks),
        "conflicts": conflicts,
    }


def _build_existing_id_maps(
    from_catalog: CatalogModel,
    to_catalog: CatalogModel,
) -> dict[str, dict[int, int]]:
    """Ortak belge ve sürümler için mevcut `from_id -> to_id` eşleme tablolarını çıkarır."""
    f_conn = from_catalog._conn
    t_conn = to_catalog._conn

    maps: dict[str, dict[int, int]] = {
        "doc": {},
        "version": {},
        "section": {},
        "chunk": {},
        "section_profile": {},
        "document_profile": {},
        "fact": {},
    }

    f_docs = {str(r["file_path"]): int(r["id"]) for r in f_conn.execute("SELECT id, file_path FROM documents").fetchall()}
    t_docs = {str(r["file_path"]): int(r["id"]) for r in t_conn.execute("SELECT id, file_path FROM documents").fetchall()}

    for fpath, f_doc_id in f_docs.items():
        t_doc_id = t_docs.get(fpath)
        if t_doc_id is None:
            continue
        maps["doc"][f_doc_id] = t_doc_id

        f_vers = {
            (int(r["version_number"]), str(r["sha256"] or "")): int(r["id"])
            for r in f_conn.execute(
                "SELECT id, version_number, sha256 FROM document_versions WHERE doc_id = ?",
                (f_doc_id,),
            ).fetchall()
        }
        t_vers = {
            (int(r["version_number"]), str(r["sha256"] or "")): int(r["id"])
            for r in t_conn.execute(
                "SELECT id, version_number, sha256 FROM document_versions WHERE doc_id = ?",
                (t_doc_id,),
            ).fetchall()
        }
        for vkey, f_ver_id in f_vers.items():
            t_ver_id = t_vers.get(vkey)
            if t_ver_id is None:
                continue
            maps["version"][f_ver_id] = t_ver_id

            f_secs = [
                dict(r)
                for r in f_conn.execute(
                    "SELECT id, section_id, char_start FROM sections WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (f_doc_id, f_ver_id),
                ).fetchall()
            ]
            t_secs = [
                dict(r)
                for r in t_conn.execute(
                    "SELECT id, section_id, char_start FROM sections WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (t_doc_id, t_ver_id),
                ).fetchall()
            ]
            t_sec_by_key = {(str(r["section_id"] or ""), int(r["char_start"] or 0)): int(r["id"]) for r in t_secs}
            for idx, fs in enumerate(f_secs):
                skey = (str(fs["section_id"] or ""), int(fs["char_start"] or 0))
                if skey in t_sec_by_key:
                    maps["section"][int(fs["id"])] = t_sec_by_key[skey]
                elif idx < len(t_secs):
                    maps["section"][int(fs["id"])] = int(t_secs[idx]["id"])

            f_chks = {
                int(r["chunk_index"]): int(r["id"])
                for r in f_conn.execute(
                    "SELECT id, chunk_index FROM chunks WHERE doc_id = ? AND version_id = ?",
                    (f_doc_id, f_ver_id),
                ).fetchall()
            }
            t_chks = {
                int(r["chunk_index"]): int(r["id"])
                for r in t_conn.execute(
                    "SELECT id, chunk_index FROM chunks WHERE doc_id = ? AND version_id = ?",
                    (t_doc_id, t_ver_id),
                ).fetchall()
            }
            for cidx, f_cid in f_chks.items():
                if cidx in t_chks:
                    maps["chunk"][f_cid] = t_chks[cidx]

            f_sps = [
                dict(r)
                for r in f_conn.execute(
                    "SELECT id, section_id, char_start FROM section_profiles WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (f_doc_id, f_ver_id),
                ).fetchall()
            ]
            t_sps = [
                dict(r)
                for r in t_conn.execute(
                    "SELECT id, section_id, char_start FROM section_profiles WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (t_doc_id, t_ver_id),
                ).fetchall()
            ]
            t_sp_by_key = {(str(r["section_id"] or ""), int(r["char_start"] or 0)): int(r["id"]) for r in t_sps}
            for idx, fsp in enumerate(f_sps):
                spkey = (str(fsp["section_id"] or ""), int(fsp["char_start"] or 0))
                if spkey in t_sp_by_key:
                    maps["section_profile"][int(fsp["id"])] = t_sp_by_key[spkey]
                elif idx < len(t_sps):
                    maps["section_profile"][int(fsp["id"])] = int(t_sps[idx]["id"])

            f_dps = [
                int(r["id"])
                for r in f_conn.execute(
                    "SELECT id FROM document_profiles WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (f_doc_id, f_ver_id),
                ).fetchall()
            ]
            t_dps = [
                int(r["id"])
                for r in t_conn.execute(
                    "SELECT id FROM document_profiles WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (t_doc_id, t_ver_id),
                ).fetchall()
            ]
            for idx, f_dp_id in enumerate(f_dps):
                if idx < len(t_dps):
                    maps["document_profile"][f_dp_id] = t_dps[idx]

            f_facts = [
                dict(r)
                for r in f_conn.execute(
                    "SELECT id, fact_type, fact_value, char_start FROM extracted_facts WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (f_doc_id, f_ver_id),
                ).fetchall()
            ]
            t_facts = [
                dict(r)
                for r in t_conn.execute(
                    "SELECT id, fact_type, fact_value, char_start FROM extracted_facts WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (t_doc_id, t_ver_id),
                ).fetchall()
            ]
            t_fact_by_key = {
                (str(r["fact_type"] or ""), str(r["fact_value"] or ""), int(r["char_start"] or 0)): int(r["id"])
                for r in t_facts
            }
            for idx, ff in enumerate(f_facts):
                fkey = (str(ff["fact_type"] or ""), str(ff["fact_value"] or ""), int(ff["char_start"] or 0))
                if fkey in t_fact_by_key:
                    maps["fact"][int(ff["id"])] = t_fact_by_key[fkey]
                elif idx < len(t_facts):
                    maps["fact"][int(ff["id"])] = int(t_facts[idx]["id"])

    return maps


def _copy_and_reembed_document_versions(
    from_catalog: CatalogModel,
    to_catalog: CatalogModel,
    from_doc_id: int,
    to_doc_id: Optional[int],
    target_ollama: OllamaModel,
    target_vector_store: Optional[VectorStoreService],
    id_maps: dict[str, dict[int, int]],
    use_remote_if_available: bool = True,
) -> dict[str, Any]:
    """Kaynaktaki belgenin eksik tüm ara ve aktif sürümlerini kronolojik sırayla hedefe kopyalar.

    - Pasif ara sürümler (`is_active=0`): `document_versions`, `source_extractions`, `sections`,
      `chunks`, `cells`, `section_profiles`, `document_profiles` ve `extracted_facts` kayıtlarıyla
      birlikte SQLite'a yazılır; böylece eski sürüme yapılan atıflar ve `SourceViewModel.source` /
      `SourceViewModel.trace` çağrıları ara sürüm metnini eksiksiz açar. Pasif sürümler
      `chunks_fts` ve Qdrant aktif indeksine eklenmez.
    - Aktif sürüm (`is_active=1` ve `is_deleted=0`): hedef profilin embedding modeli ve digest'i
      ile yeniden vektörlenir, `chunks_fts` ve Qdrant koleksiyonuna yazılır; belgenin önceki
      sürümlerine ait Qdrant vektörleri temizlenir.
    """
    f_conn = from_catalog._conn
    t_conn = to_catalog._conn

    f_doc = _row_dict(f_conn.execute("SELECT * FROM documents WHERE id = ?", (from_doc_id,)).fetchone())
    f_versions = [
        _row_dict(r)
        for r in f_conn.execute(
            "SELECT * FROM document_versions WHERE doc_id = ? ORDER BY version_number ASC, id ASC",
            (from_doc_id,),
        ).fetchall()
    ]
    t_versions = (
        [
            _row_dict(r)
            for r in t_conn.execute(
                "SELECT * FROM document_versions WHERE doc_id = ? ORDER BY version_number ASC, id ASC",
                (int(to_doc_id),),
            ).fetchall()
        ]
        if to_doc_id is not None
        else []
    )

    common_k = _common_version_prefix_len(f_versions, t_versions)
    for idx in range(common_k):
        id_maps["version"][int(f_versions[idx]["id"])] = int(t_versions[idx]["id"])

    missing_versions = f_versions[common_k:]
    is_eg2 = OllamaModel.is_embeddinggemma2_model(target_ollama.embedding_model)
    emb_model_used = target_ollama.embedding_model

    # Aktif olan ve vektörlenmesi gereken sürüm(ler) için yazma işlemi başlamadan önce vektörleri hesapla
    precomputed_vectors: dict[int, dict[str, Any]] = {}
    for f_ver in missing_versions:
        ver_id = int(f_ver["id"])
        ver_is_active = int(f_ver.get("is_active") or 0) == 1 and int(f_doc.get("is_deleted") or 0) == 0
        f_chunks = [
            _row_dict(r)
            for r in f_conn.execute(
                "SELECT * FROM chunks WHERE doc_id = ? AND version_id = ? ORDER BY chunk_index ASC, id ASC",
                (from_doc_id, ver_id),
            ).fetchall()
        ]
        f_sec_profiles = [
            _row_dict(r)
            for r in f_conn.execute(
                "SELECT * FROM section_profiles WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                (from_doc_id, ver_id),
            ).fetchall()
        ]
        f_doc_profiles = [
            _row_dict(r)
            for r in f_conn.execute(
                "SELECT * FROM document_profiles WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                (from_doc_id, ver_id),
            ).fetchall()
        ]
        chunk_vecs: list[list[float]] = []
        sec_vecs: list[list[float]] = []
        doc_vecs: list[list[float]] = []
        if ver_is_active:
            if f_chunks:
                l3_pairs = [
                    _format_row_text_and_title(3, {**c, "file_name": f_doc["file_name"]})
                    for c in f_chunks
                ]
                kwargs_l3: dict[str, Any] = {"use_remote_if_available": use_remote_if_available}
                if is_eg2:
                    kwargs_l3["input_role"] = "document"
                    kwargs_l3["titles"] = [p[1] for p in l3_pairs]
                chunk_vecs, emb_model_used = target_ollama.embed_texts([p[0] for p in l3_pairs], **kwargs_l3)
            if f_sec_profiles:
                l2_pairs = [
                    _format_row_text_and_title(2, {**sp, "file_name": f_doc["file_name"]})
                    for sp in f_sec_profiles
                ]
                kwargs_l2: dict[str, Any] = {"use_remote_if_available": use_remote_if_available}
                if is_eg2:
                    kwargs_l2["input_role"] = "document"
                    kwargs_l2["titles"] = [p[1] for p in l2_pairs]
                sec_vecs, _ = target_ollama.embed_texts([p[0] for p in l2_pairs], **kwargs_l2)
            if f_doc_profiles:
                l1_pairs = [
                    _format_row_text_and_title(1, {**dp, "file_name": f_doc["file_name"]})
                    for dp in f_doc_profiles
                ]
                kwargs_l1: dict[str, Any] = {"use_remote_if_available": use_remote_if_available}
                if is_eg2:
                    kwargs_l1["input_role"] = "document"
                    kwargs_l1["titles"] = [p[1] for p in l1_pairs]
                doc_vecs, _ = target_ollama.embed_texts([p[0] for p in l1_pairs], **kwargs_l1)

            sample_vec = chunk_vecs[0] if chunk_vecs else (sec_vecs[0] if sec_vecs else (doc_vecs[0] if doc_vecs else None))
            if target_vector_store is not None and target_vector_store.enabled and sample_vec is not None:
                live_digest = getattr(target_ollama, "last_embed_model_digest", None) or target_ollama.get_live_embedding_digest()
                target_vector_store.validate_model_compatibility(
                    incoming_model=emb_model_used,
                    vector_dim=len(sample_vec),
                    require_dense=is_eg2,
                    allow_recreate=False,
                    incoming_digest=live_digest,
                    catalog_digest=to_catalog.get_recorded_embedding_digest(),
                )
        precomputed_vectors[ver_id] = {
            "is_active": ver_is_active,
            "chunks": f_chunks,
            "sec_profiles": f_sec_profiles,
            "doc_profiles": f_doc_profiles,
            "chunk_vecs": chunk_vecs,
            "sec_vecs": sec_vecs,
            "doc_vecs": doc_vecs,
        }

    # Eğer yeni sürüm eklenmemiş ama aktif sürüm veya silinme durumu değişmişse (ör. sadece restore)
    active_f_ver = next((v for v in reversed(f_versions) if int(v.get("is_active") or 0) == 1), None)
    qdrant_points: list[dict[str, Any]] = []
    copied_versions_meta: list[dict[str, Any]] = []
    target_active_ver_id: Optional[int] = None

    with _bypass_write_gate(), to_catalog.atomic():
        cur = t_conn.cursor()
        if to_doc_id is not None:
            target_doc_id = int(to_doc_id)
            old_chunk_ids = [r["id"] for r in cur.execute("SELECT id FROM chunks WHERE doc_id = ?", (target_doc_id,)).fetchall()]
            for cid in old_chunk_ids:
                cur.execute("DELETE FROM chunks_fts WHERE rowid = ?", (cid,))
            cur.execute(
                """
                UPDATE documents
                SET file_name=?, extension=?, category=?, size_bytes=?, sha256=?, modified_at=?,
                    health_status=?, confidentiality=?, status_detail=?, page_or_sheet_count=?,
                    is_indexed=?, is_deleted=?, indexed_at=?
                WHERE id=?
                """,
                (
                    f_doc["file_name"],
                    f_doc["extension"],
                    f_doc["category"],
                    f_doc["size_bytes"],
                    f_doc["sha256"],
                    f_doc["modified_at"],
                    f_doc["health_status"],
                    f_doc["confidentiality"],
                    f_doc["status_detail"],
                    f_doc["page_or_sheet_count"],
                    f_doc["is_indexed"],
                    f_doc["is_deleted"],
                    f_doc["indexed_at"],
                    target_doc_id,
                ),
            )
            cur.execute("UPDATE document_versions SET is_active = 0 WHERE doc_id = ?", (target_doc_id,))
        else:
            cur.execute(
                """
                INSERT INTO documents (
                    file_path, file_name, extension, category, size_bytes, sha256, modified_at,
                    health_status, confidentiality, status_detail, page_or_sheet_count,
                    is_indexed, is_deleted, indexed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f_doc["file_path"],
                    f_doc["file_name"],
                    f_doc["extension"],
                    f_doc["category"],
                    f_doc["size_bytes"],
                    f_doc["sha256"],
                    f_doc["modified_at"],
                    f_doc["health_status"],
                    f_doc["confidentiality"],
                    f_doc["status_detail"],
                    f_doc["page_or_sheet_count"],
                    f_doc["is_indexed"],
                    f_doc["is_deleted"],
                    f_doc["indexed_at"],
                ),
            )
            target_doc_id = int(cur.lastrowid or 0)

        id_maps["doc"][from_doc_id] = target_doc_id
        target_idx_ver_id = to_catalog.ensure_default_index_version(embedding_model=emb_model_used)

        # Ortak prefix sürümlerinden biri kaynakta aktifse onu aktif işaretle
        if active_f_ver is not None and int(active_f_ver["id"]) in id_maps["version"]:
            mapped_active_vid = id_maps["version"][int(active_f_ver["id"])]
            if int(f_doc.get("is_deleted") or 0) == 0:
                cur.execute("UPDATE document_versions SET is_active = 1 WHERE id = ?", (mapped_active_vid,))
                target_active_ver_id = mapped_active_vid
                active_chunks = cur.execute(
                    "SELECT id, text, normalized_text, section_path, section_title FROM chunks WHERE doc_id = ? AND version_id = ? ORDER BY chunk_index ASC",
                    (target_doc_id, mapped_active_vid),
                ).fetchall()
                for ach in active_chunks:
                    cur.execute(
                        "INSERT INTO chunks_fts (rowid, text, normalized_text, file_name, section_title) VALUES (?, ?, ?, ?, ?)",
                        (
                            int(ach["id"]),
                            ach["text"],
                            ach["normalized_text"] or normalize_turkish(ach["text"] or ""),
                            f_doc["file_name"],
                            ach["section_path"] or ach["section_title"] or "",
                        ),
                    )

        # Eksik ara ve son sürümleri kronolojik sırayla (`v2`, `v3`, ...) ekle
        for f_ver in missing_versions:
            f_ver_id = int(f_ver["id"])
            ver_bundle = precomputed_vectors[f_ver_id]
            ver_is_active = bool(ver_bundle["is_active"])
            f_chunks = ver_bundle["chunks"]
            f_sec_profiles = ver_bundle["sec_profiles"]
            f_doc_profiles = ver_bundle["doc_profiles"]
            chunk_vecs = ver_bundle["chunk_vecs"]
            sec_vecs = ver_bundle["sec_vecs"]
            doc_vecs = ver_bundle["doc_vecs"]

            f_sections = [
                _row_dict(r)
                for r in f_conn.execute(
                    "SELECT * FROM sections WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (from_doc_id, f_ver_id),
                ).fetchall()
            ]
            f_cells = [
                _row_dict(r)
                for r in f_conn.execute(
                    "SELECT * FROM cells WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (from_doc_id, f_ver_id),
                ).fetchall()
            ]
            f_extraction = (
                _row_dict(r)
                if (r := f_conn.execute("SELECT * FROM source_extractions WHERE version_id = ?", (f_ver_id,)).fetchone())
                else None
            )
            f_facts = [
                _row_dict(r)
                for r in f_conn.execute(
                    "SELECT * FROM extracted_facts WHERE doc_id = ? AND version_id = ? ORDER BY id ASC",
                    (from_doc_id, f_ver_id),
                ).fetchall()
            ]

            cur.execute(
                """
                INSERT INTO document_versions (
                    doc_id, version_number, sha256, size_bytes, modified_at, recorded_at, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target_doc_id,
                    int(f_ver["version_number"]),
                    f_ver["sha256"],
                    f_ver["size_bytes"],
                    f_ver["modified_at"],
                    f_ver["recorded_at"],
                    1 if ver_is_active else 0,
                ),
            )
            target_ver_id = int(cur.lastrowid or 0)
            id_maps["version"][f_ver_id] = target_ver_id
            if ver_is_active:
                target_active_ver_id = target_ver_id

            if f_extraction is not None:
                cur.execute(
                    """
                    INSERT OR REPLACE INTO source_extractions (
                        version_id, pipeline_version, full_text, extraction_json, captured_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        target_ver_id,
                        f_extraction["pipeline_version"],
                        f_extraction["full_text"],
                        f_extraction["extraction_json"],
                        f_extraction["captured_at"],
                    ),
                )

            sec_id_map: dict[int, int] = {}
            for sec in f_sections:
                cur.execute(
                    """
                    INSERT INTO sections (
                        doc_id, version_id, section_id, title, level, parent_section_id,
                        section_path, element_type, page_start, page_end, char_start, char_end, content
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_doc_id,
                        target_ver_id,
                        sec["section_id"],
                        sec["title"],
                        sec["level"],
                        sec["parent_section_id"],
                        sec["section_path"],
                        sec["element_type"],
                        sec["page_start"],
                        sec["page_end"],
                        sec["char_start"],
                        sec["char_end"],
                        sec["content"],
                    ),
                )
                new_sec_id = int(cur.lastrowid or 0)
                sec_id_map[int(sec["id"])] = new_sec_id
                id_maps["section"][int(sec["id"])] = new_sec_id

            chunk_id_map: dict[int, int] = {}
            for idx, ch in enumerate(f_chunks):
                vec = chunk_vecs[idx] if (ver_is_active and idx < len(chunk_vecs)) else None
                vec_json = json.dumps(vec) if vec is not None else None
                vec_dim = len(vec) if vec is not None else None
                norm_txt = ch.get("normalized_text") or normalize_turkish(ch["text"])
                cur.execute(
                    """
                    INSERT INTO chunks (
                        doc_id, version_id, chunk_index, text, normalized_text,
                        char_start, char_end, page_number, section_title, section_id,
                        section_path, element_type, is_table, embedding_json, embedding_model, embedding_dim
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_doc_id,
                        target_ver_id,
                        ch["chunk_index"],
                        ch["text"],
                        norm_txt,
                        ch["char_start"],
                        ch["char_end"],
                        ch["page_number"],
                        ch["section_title"],
                        ch["section_id"],
                        ch["section_path"],
                        ch["element_type"],
                        ch["is_table"],
                        vec_json,
                        emb_model_used if vec is not None else None,
                        vec_dim,
                    ),
                )
                new_cid = int(cur.lastrowid or 0)
                chunk_id_map[int(ch["id"])] = new_cid
                id_maps["chunk"][int(ch["id"])] = new_cid

                if ver_is_active:
                    cur.execute(
                        """
                        INSERT INTO chunks_fts (rowid, text, normalized_text, file_name, section_title)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            new_cid,
                            ch["text"],
                            norm_txt,
                            f_doc["file_name"],
                            ch.get("section_path") or ch.get("section_title") or "",
                        ),
                    )
                    if vec is not None:
                        qdrant_points.append(
                            {
                                "level": 3,
                                "record_id": new_cid,
                                "doc_id": target_doc_id,
                                "version_id": target_ver_id,
                                "vector": vec,
                                "embedding_model": emb_model_used,
                                "payload": {
                                    "chunk_index": int(ch["chunk_index"]),
                                    "page_number": ch["page_number"],
                                    "section_id": ch["section_id"] or "",
                                    "section_title": ch["section_title"] or "",
                                    "file_name": f_doc["file_name"],
                                    "file_path": f_doc["file_path"],
                                    "confidentiality": f_doc["confidentiality"],
                                    "text_preview": str(ch["text"] or "")[:300],
                                },
                            }
                        )

            for cell in f_cells:
                cur.execute(
                    """
                    INSERT INTO cells (
                        doc_id, version_id, sheet_name, cell_address, row_index, col_index,
                        raw_value, data_type, column_header, formula, cached_value
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_doc_id,
                        target_ver_id,
                        cell["sheet_name"],
                        cell["cell_address"],
                        cell["row_index"],
                        cell["col_index"],
                        cell["raw_value"],
                        cell["data_type"],
                        cell["column_header"],
                        cell["formula"],
                        cell["cached_value"],
                    ),
                )

            sp_id_map: dict[int, int] = {}
            for idx, sp in enumerate(f_sec_profiles):
                vec = sec_vecs[idx] if (ver_is_active and idx < len(sec_vecs)) else None
                vec_json = json.dumps(vec) if vec is not None else None
                vec_dim = len(vec) if vec is not None else None
                old_cids = json.loads(sp.get("source_chunk_ids_json") or "[]")
                mapped_cids = [chunk_id_map.get(int(cid), id_maps["chunk"].get(int(cid), int(cid))) for cid in old_cids if isinstance(cid, (int, str))]
                raw_sec_db_id = int(sp.get("section_db_id") or 0)
                mapped_sec_db_id = sec_id_map.get(raw_sec_db_id, id_maps["section"].get(raw_sec_db_id, raw_sec_db_id))
                norm_summary = sp.get("normalized_summary") or normalize_turkish(sp.get("summary") or "")
                cur.execute(
                    """
                    INSERT INTO section_profiles (
                        doc_id, version_id, index_version_id, section_db_id, section_id,
                        section_title, section_path, page_start, page_end, char_start, char_end,
                        summary, normalized_summary, key_concepts_json, key_amounts_json, key_dates_json,
                        exceptions_notes_json, source_chunk_ids_json, embedding_json,
                        embedding_model, embedding_dim, analysis_state, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_doc_id,
                        target_ver_id,
                        target_idx_ver_id,
                        mapped_sec_db_id,
                        sp["section_id"],
                        sp["section_title"],
                        sp["section_path"],
                        sp["page_start"],
                        sp["page_end"],
                        sp["char_start"],
                        sp["char_end"],
                        sp["summary"],
                        norm_summary,
                        sp.get("key_concepts_json") or "[]",
                        sp.get("key_amounts_json") or "[]",
                        sp.get("key_dates_json") or "[]",
                        sp.get("exceptions_notes_json") or "[]",
                        json.dumps(mapped_cids, ensure_ascii=False),
                        vec_json,
                        emb_model_used if vec is not None else None,
                        vec_dim,
                        sp.get("analysis_state") or "draft",
                        sp["created_at"],
                    ),
                )
                new_sp_id = int(cur.lastrowid or 0)
                sp_id_map[int(sp["id"])] = new_sp_id
                id_maps["section_profile"][int(sp["id"])] = new_sp_id
                if ver_is_active and vec is not None:
                    qdrant_points.append(
                        {
                            "level": 2,
                            "record_id": new_sp_id,
                            "doc_id": target_doc_id,
                            "version_id": target_ver_id,
                            "vector": vec,
                            "embedding_model": emb_model_used,
                            "payload": {
                                "section_id": sp["section_id"] or "",
                                "section_title": sp["section_title"] or "",
                                "section_path": sp["section_path"] or "",
                                "page_start": sp["page_start"],
                                "page_end": sp["page_end"],
                                "file_name": f_doc["file_name"],
                                "file_path": f_doc["file_path"],
                                "confidentiality": f_doc["confidentiality"],
                                "analysis_state": sp.get("analysis_state") or "draft",
                            },
                        }
                    )

            for idx, dp in enumerate(f_doc_profiles):
                vec = doc_vecs[idx] if (ver_is_active and idx < len(doc_vecs)) else None
                vec_json = json.dumps(vec) if vec is not None else None
                vec_dim = len(vec) if vec is not None else None
                old_sp_ids = json.loads(dp.get("section_profile_ids_json") or "[]")
                mapped_sp_ids = [sp_id_map.get(int(sid), id_maps["section_profile"].get(int(sid), int(sid))) for sid in old_sp_ids if isinstance(sid, (int, str))]
                old_sec_map = json.loads(dp.get("section_map_json") or "[]")
                if isinstance(old_sec_map, list):
                    for sm_item in old_sec_map:
                        if isinstance(sm_item, dict) and sm_item.get("profile_id") is not None:
                            old_pid = int(sm_item["profile_id"])
                            sm_item["profile_id"] = sp_id_map.get(old_pid, id_maps["section_profile"].get(old_pid, old_pid))
                norm_overall = dp.get("normalized_summary") or normalize_turkish(dp.get("overall_summary") or "")
                doc_type_val = dp.get("document_type") or dp.get("doc_type") or ""
                cur.execute(
                    """
                    INSERT INTO document_profiles (
                        doc_id, version_id, index_version_id, document_type, subject, purpose, scope,
                        overall_summary, normalized_summary, key_entities_json,
                        related_project_codes_json, section_map_json, section_profile_ids_json,
                        embedding_json, embedding_model, embedding_dim, analysis_state, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_doc_id,
                        target_ver_id,
                        target_idx_ver_id,
                        doc_type_val,
                        dp.get("subject") or "",
                        dp.get("purpose") or "",
                        dp.get("scope") or "",
                        dp.get("overall_summary") or "",
                        norm_overall,
                        dp.get("key_entities_json") or "[]",
                        dp.get("related_project_codes_json") or "[]",
                        json.dumps(old_sec_map, ensure_ascii=False) if isinstance(old_sec_map, list) else (dp.get("section_map_json") or "[]"),
                        json.dumps(mapped_sp_ids, ensure_ascii=False),
                        vec_json,
                        emb_model_used if vec is not None else None,
                        vec_dim,
                        dp.get("analysis_state") or "draft",
                        dp["created_at"],
                    ),
                )
                new_dp_id = int(cur.lastrowid or 0)
                id_maps["document_profile"][int(dp["id"])] = new_dp_id
                if ver_is_active and vec is not None:
                    qdrant_points.append(
                        {
                            "level": 1,
                            "record_id": new_dp_id,
                            "doc_id": target_doc_id,
                            "version_id": target_ver_id,
                            "vector": vec,
                            "embedding_model": emb_model_used,
                            "payload": {
                                "doc_type": doc_type_val,
                                "subject": dp.get("subject") or "",
                                "file_name": f_doc["file_name"],
                                "file_path": f_doc["file_path"],
                                "confidentiality": f_doc["confidentiality"],
                                "analysis_state": dp.get("analysis_state") or "draft",
                            },
                        }
                    )

            for fact in f_facts:
                raw_sec_db = fact.get("section_db_id")
                mapped_sec_db = (
                    sec_id_map.get(int(raw_sec_db), id_maps["section"].get(int(raw_sec_db)))
                    if raw_sec_db is not None
                    else None
                )
                raw_cid = fact.get("chunk_id")
                mapped_cid = (
                    chunk_id_map.get(int(raw_cid), id_maps["chunk"].get(int(raw_cid)))
                    if raw_cid is not None
                    else None
                )
                cur.execute(
                    """
                    INSERT INTO extracted_facts (
                        doc_id, version_id, section_db_id, chunk_id,
                        fact_type, fact_key, fact_value, unit,
                        page_number, char_start, char_end,
                        evidence_quote, confidence, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_doc_id,
                        target_ver_id,
                        mapped_sec_db,
                        mapped_cid,
                        fact["fact_type"],
                        fact["fact_key"],
                        fact["fact_value"],
                        fact.get("unit"),
                        int(fact.get("page_number") or 1),
                        int(fact.get("char_start") or 0),
                        int(fact.get("char_end") or 0),
                        fact.get("evidence_quote") or fact.get("raw_quote") or "",
                        float(fact.get("confidence") or 1.0),
                        fact["created_at"],
                    ),
                )
                id_maps["fact"][int(fact["id"])] = int(cur.lastrowid or 0)

            copied_versions_meta.append(
                {
                    "version_number": int(f_ver["version_number"]),
                    "from_version_id": f_ver_id,
                    "to_version_id": target_ver_id,
                    "sha256": f_ver["sha256"],
                    "is_active": ver_is_active,
                }
            )

        effective_searchable_vid = (
            target_active_ver_id
            if int(f_doc.get("is_deleted") or 0) == 0
            else None
        )
        if effective_searchable_vid is None and int(f_doc.get("is_deleted") or 0) == 0:
            row_act = cur.execute(
                "SELECT id FROM document_versions WHERE doc_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
                (target_doc_id,),
            ).fetchone()
            effective_searchable_vid = int(row_act["id"]) if row_act else None
        if not (target_vector_store is not None and target_vector_store.enabled):
            cur.execute(
                "UPDATE documents SET searchable_version_id = ? WHERE id = ?",
                (effective_searchable_vid, target_doc_id),
            )

    if target_vector_store is not None and target_vector_store.enabled:
        if qdrant_points:
            written = target_vector_store.upsert_points(qdrant_points, recreate_on_dim_mismatch=False)
            if written != len(qdrant_points):
                raise RuntimeError(
                    f"Uzlaştırma sırasında Qdrant vektör yazımı eksik kaldı ({written}/{len(qdrant_points)})."
                )
        if target_active_ver_id is not None:
            target_vector_store.delete_obsolete_doc_versions(target_doc_id, target_active_ver_id)
        with _bypass_write_gate(), to_catalog.atomic():
            to_catalog._conn.execute(
                "UPDATE documents SET searchable_version_id = ? WHERE id = ?",
                (effective_searchable_vid, target_doc_id),
            )

    return {
        "file_path": f_doc["file_path"],
        "file_name": f_doc["file_name"],
        "from_doc_id": from_doc_id,
        "target_doc_id": target_doc_id,
        "target_version_id": target_active_ver_id,
        "copied_versions": copied_versions_meta,
        "embedding_model": emb_model_used,
        "reembedded_points": len(qdrant_points),
    }


def _rewrite_citation_item(cit: dict[str, Any], id_maps: dict[str, dict[int, int]]) -> dict[str, Any]:
    out = dict(cit)
    if out.get("doc_id") is not None:
        try:
            old_did = int(out["doc_id"])
            if old_did in id_maps["doc"]:
                out["doc_id"] = id_maps["doc"][old_did]
        except (TypeError, ValueError):
            pass

    if out.get("version_id") is not None:
        try:
            old_vid = int(out["version_id"])
            if old_vid in id_maps["version"]:
                out["version_id"] = id_maps["version"][old_vid]
        except (TypeError, ValueError):
            pass

    if out.get("chunk_id") is not None:
        try:
            old_cid = int(out["chunk_id"])
            if old_cid in id_maps["chunk"]:
                out["chunk_id"] = id_maps["chunk"][old_cid]
        except (TypeError, ValueError):
            pass

    lvl = out.get("level")
    if out.get("source_id") is not None:
        try:
            old_sid = int(out["source_id"])
            lvl_int = int(lvl) if lvl is not None else 3
            if lvl_int == 1 and old_sid in id_maps["document_profile"]:
                out["source_id"] = id_maps["document_profile"][old_sid]
            elif lvl_int == 2 and old_sid in id_maps["section_profile"]:
                out["source_id"] = id_maps["section_profile"][old_sid]
            elif lvl_int == 3:
                if old_sid in id_maps["chunk"]:
                    out["source_id"] = id_maps["chunk"][old_sid]
                elif old_sid in id_maps["fact"]:
                    out["source_id"] = id_maps["fact"][old_sid]
        except (TypeError, ValueError):
            pass
    return out


def _reconcile_chat_history(
    from_catalog: CatalogModel,
    to_catalog: CatalogModel,
    id_maps: Optional[dict[str, dict[int, int]]] = None,
) -> dict[str, int]:
    f_conn = from_catalog._conn
    t_conn = to_catalog._conn
    copied_sessions = 0
    copied_messages = 0
    remapped_citations = 0

    from_sessions = [_row_dict(r) for r in f_conn.execute("SELECT * FROM chat_sessions ORDER BY created_at ASC").fetchall()]
    with _bypass_write_gate(), to_catalog.atomic():
        cur = t_conn.cursor()
        for fsess in from_sessions:
            sid = str(fsess["id"])
            existing = cur.execute("SELECT * FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
            if not existing:
                cur.execute(
                    """
                    INSERT INTO chat_sessions (id, title, mode, model_name, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid,
                        fsess["title"],
                        fsess["mode"],
                        fsess["model_name"],
                        fsess["created_at"],
                        fsess["updated_at"],
                    ),
                )
                copied_sessions += 1
                existing_count = 0
            else:
                cur.execute(
                    "UPDATE chat_sessions SET title=?, mode=?, model_name=?, updated_at=? WHERE id=?",
                    (fsess["title"], fsess["mode"], fsess["model_name"], fsess["updated_at"], sid),
                )
                existing_count = int(
                    cur.execute("SELECT COUNT(*) FROM chat_messages WHERE session_id = ?", (sid,)).fetchone()[0]
                )

            f_msgs = [
                _row_dict(m)
                for m in f_conn.execute(
                    "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                    (sid,),
                ).fetchall()
            ]
            for m in f_msgs[existing_count:]:
                raw_cits = m.get("citations_json") or "[]"
                if id_maps:
                    try:
                        parsed_cits = json.loads(raw_cits)
                        if isinstance(parsed_cits, list):
                            new_cits = []
                            for c_item in parsed_cits:
                                if isinstance(c_item, dict):
                                    mapped_c = _rewrite_citation_item(c_item, id_maps)
                                    if mapped_c != c_item:
                                        remapped_citations += 1
                                    new_cits.append(mapped_c)
                                else:
                                    new_cits.append(c_item)
                            raw_cits = json.dumps(new_cits, ensure_ascii=False)
                    except Exception:
                        pass

                cur.execute(
                    """
                    INSERT INTO chat_messages (
                        session_id, role, content, mode, meta, provider_used, thinking,
                        citations_json, notes_json, executed_scripts_json, file_exports_json,
                        status, coverage_json, calculations_json, warnings_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid,
                        m["role"],
                        m["content"],
                        m["mode"],
                        m["meta"],
                        m["provider_used"],
                        m["thinking"],
                        raw_cits,
                        m["notes_json"],
                        m["executed_scripts_json"],
                        m["file_exports_json"],
                        m.get("status") or "completed",
                        m.get("coverage_json") or "{}",
                        m.get("calculations_json") or "[]",
                        m.get("warnings_json") or "[]",
                        m["created_at"],
                    ),
                )
                copied_messages += 1

    return {
        "copied_sessions": copied_sessions,
        "copied_messages": copied_messages,
        "remapped_citations": remapped_citations,
    }


def _reconcile_processing_jobs_and_tasks(
    from_catalog: CatalogModel,
    to_catalog: CatalogModel,
    id_maps: dict[str, dict[int, int]],
    target_embedding_model: str,
) -> dict[str, Any]:
    """`processing_jobs` (ve analiz tabloları) ile `task_runs`/`task_steps` kayıtlarını idempotent olarak uzlaştırır.

    Kurallar:
    - Kaynakta `status='running'` olan bir `processing_jobs` kaydı başka süreçte hâlâ çalışıyormuş gibi
      varsayılmaz; `attempt_count < max_retries` ise `'pending'` (yeniden denenebilir), değilse `'failed'`
      durumuna çekilir.
    - Kaynakta `status='running'` olan bir `task_runs` / `task_steps` kaydı tamamlanan adımları korunarak
      `status='partial'` / `'pending'` (devam ettirilebilir) durumuna çekilir.
    - Tüm `doc_id`, `version_id`, `section_db_id`, `fact_id` ve `source_versions_json` referansları
      hedef kataloğun birincil anahtarlarına dönüştürülür.
    """
    f_conn = from_catalog._conn
    t_conn = to_catalog._conn
    job_id_map: dict[int, int] = {}
    inserted_jobs = 0
    updated_jobs = 0
    recovered_running_jobs = 0
    synced_tasks = 0
    synced_task_steps = 0
    recovered_running_tasks = 0

    STATUS_PRIORITY = {
        "pending": 0,
        "running": 1,
        "failed": 2,
        "skipped": 3,
        "completed": 4,
    }

    with _bypass_write_gate(), to_catalog.atomic():
        cur = t_conn.cursor()
        target_default_idx_id = to_catalog.ensure_default_index_version(embedding_model=target_embedding_model)

        # index_versions eşlemesi
        idx_ver_map: dict[int, int] = {}
        for f_iv in f_conn.execute("SELECT * FROM index_versions ORDER BY id ASC").fetchall():
            vtag = str(f_iv["version_tag"])
            t_iv = cur.execute("SELECT id FROM index_versions WHERE version_tag = ?", (vtag,)).fetchone()
            if t_iv:
                idx_ver_map[int(f_iv["id"])] = int(t_iv["id"])
            else:
                idx_ver_map[int(f_iv["id"])] = target_default_idx_id

        # processing_jobs aktarımı
        f_jobs = [_row_dict(r) for r in f_conn.execute("SELECT * FROM processing_jobs ORDER BY id ASC").fetchall()]
        for fj in f_jobs:
            old_job_id = int(fj["id"])
            old_doc_id = int(fj["doc_id"])
            old_ver_id = int(fj["version_id"])
            if old_doc_id not in id_maps["doc"] or old_ver_id not in id_maps["version"]:
                continue
            new_doc_id = id_maps["doc"][old_doc_id]
            new_ver_id = id_maps["version"][old_ver_id]
            new_idx_id = idx_ver_map.get(int(fj["index_version_id"]), target_default_idx_id)
            old_sec_id = fj.get("section_db_id")
            new_sec_id = id_maps["section"].get(int(old_sec_id)) if old_sec_id is not None else None

            raw_status = str(fj.get("status") or "pending")
            attempt_cnt = int(fj.get("attempt_count") or 0)
            max_retries = int(fj.get("max_retries") or 3)
            err_msg = fj.get("error_message")
            completed_at = fj.get("completed_at")

            if raw_status == "running":
                recovered_running_jobs += 1
                if attempt_cnt < max_retries:
                    eff_status = "pending"
                    err_msg = "Profil geçişi sırasında kesilen görev yeniden kuyruğa alındı."
                else:
                    eff_status = "failed"
                    err_msg = "Profil geçişi sırasında kesilen görev azami deneme sınırına ulaştı."
                completed_at = None
            else:
                eff_status = raw_status

            existing_job = cur.execute(
                """
                SELECT id, status, attempt_count FROM processing_jobs
                WHERE doc_id = ? AND version_id = ? AND index_version_id = ?
                  AND COALESCE(section_db_id, -1) = COALESCE(?, -1) AND job_type = ?
                """,
                (new_doc_id, new_ver_id, new_idx_id, new_sec_id, fj["job_type"]),
            ).fetchone()

            if existing_job is None:
                cur.execute(
                    """
                    INSERT INTO processing_jobs (
                        doc_id, version_id, index_version_id, section_db_id,
                        job_type, status, attempt_count, max_retries,
                        error_message, started_at, completed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_doc_id,
                        new_ver_id,
                        new_idx_id,
                        new_sec_id,
                        fj["job_type"],
                        eff_status,
                        attempt_cnt,
                        max_retries,
                        err_msg,
                        fj.get("started_at"),
                        completed_at,
                    ),
                )
                new_job_id = int(cur.lastrowid or 0)
                inserted_jobs += 1
            else:
                new_job_id = int(existing_job["id"])
                ex_status = str(existing_job["status"] or "pending")
                ex_attempts = int(existing_job["attempt_count"] or 0)
                if (
                    STATUS_PRIORITY.get(eff_status, 0) > STATUS_PRIORITY.get(ex_status, 0)
                    or attempt_cnt > ex_attempts
                    or (ex_status == "running" and eff_status != "running")
                ):
                    cur.execute(
                        """
                        UPDATE processing_jobs
                        SET status = ?, attempt_count = ?, max_retries = ?,
                            error_message = ?, started_at = COALESCE(?, started_at),
                            completed_at = COALESCE(?, completed_at)
                        WHERE id = ?
                        """,
                        (
                            eff_status,
                            max(attempt_cnt, ex_attempts),
                            max_retries,
                            err_msg,
                            fj.get("started_at"),
                            completed_at,
                            new_job_id,
                        ),
                    )
                    updated_jobs += 1

            job_id_map[old_job_id] = new_job_id

        # analysis_segments, analysis_runs, analysis_evidence tabloları varsa aktar
        f_tables = {r[0] for r in f_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "analysis_segments" in f_tables:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS analysis_segments (
                    job_id INTEGER NOT NULL REFERENCES processing_jobs(id) ON DELETE CASCADE,
                    signature TEXT NOT NULL, segment_index INTEGER NOT NULL,
                    output_json TEXT NOT NULL, PRIMARY KEY(job_id, signature, segment_index)
                )
                """
            )
            for seg in f_conn.execute("SELECT * FROM analysis_segments").fetchall():
                mapped_jid = job_id_map.get(int(seg["job_id"]))
                if mapped_jid is not None:
                    cur.execute(
                        """
                        INSERT OR REPLACE INTO analysis_segments (job_id, signature, segment_index, output_json)
                        VALUES (?, ?, ?, ?)
                        """,
                        (mapped_jid, seg["signature"], int(seg["segment_index"]), seg["output_json"]),
                    )

        # task_runs ve task_steps aktarımı
        f_tasks = [_row_dict(r) for r in f_conn.execute("SELECT * FROM task_runs ORDER BY started_at ASC").fetchall()]
        for ft in f_tasks:
            tid = str(ft["task_id"])
            raw_t_status = str(ft.get("status") or "pending")
            t_err = ft.get("error_message")
            t_finished = ft.get("finished_at")
            if raw_t_status == "running":
                recovered_running_tasks += 1
                eff_t_status = "partial"
                t_err = t_err or "Profil geçişi sırasında kesildi; prepare_resume ile kaldığı adımdan devam edebilir."
            else:
                eff_t_status = raw_t_status

            raw_sv = ft.get("source_versions_json") or "[]"
            try:
                sv_list = json.loads(raw_sv)
                if isinstance(sv_list, list):
                    for sv in sv_list:
                        if isinstance(sv, dict):
                            if sv.get("doc_id") is not None and int(sv["doc_id"]) in id_maps["doc"]:
                                sv["doc_id"] = id_maps["doc"][int(sv["doc_id"])]
                            if sv.get("version_id") is not None and int(sv["version_id"]) in id_maps["version"]:
                                sv["version_id"] = id_maps["version"][int(sv["version_id"])]
                    raw_sv = json.dumps(sv_list, ensure_ascii=False)
            except Exception:
                pass

            cur.execute(
                """
                INSERT INTO task_runs (
                    task_id, task_type, session_id, query, status, model_name, model_digest,
                    source_versions_json, error_message, payload_json, metrics_json,
                    attempt_count, cancel_requested, started_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    status = excluded.status,
                    model_name = COALESCE(excluded.model_name, task_runs.model_name),
                    model_digest = COALESCE(excluded.model_digest, task_runs.model_digest),
                    source_versions_json = excluded.source_versions_json,
                    error_message = excluded.error_message,
                    payload_json = excluded.payload_json,
                    metrics_json = excluded.metrics_json,
                    attempt_count = MAX(task_runs.attempt_count, excluded.attempt_count),
                    cancel_requested = excluded.cancel_requested,
                    updated_at = excluded.updated_at,
                    finished_at = excluded.finished_at
                """,
                (
                    tid,
                    ft["task_type"],
                    ft.get("session_id"),
                    ft["query"],
                    eff_t_status,
                    ft.get("model_name"),
                    ft.get("model_digest"),
                    raw_sv,
                    t_err,
                    ft.get("payload_json") or "{}",
                    ft.get("metrics_json") or "{}",
                    int(ft.get("attempt_count") or 1),
                    int(ft.get("cancel_requested") or 0),
                    ft["started_at"],
                    ft["updated_at"],
                    t_finished,
                ),
            )
            synced_tasks += 1

            f_steps = [
                _row_dict(s)
                for s in f_conn.execute(
                    "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_order ASC, id ASC",
                    (tid,),
                ).fetchall()
            ]
            for fs in f_steps:
                s_status = str(fs.get("status") or "pending")
                s_err = fs.get("error_message")
                s_fin = fs.get("finished_at")
                if s_status == "running":
                    s_status = "pending"
                    s_err = "Profil geçişi sırasında kesilen adım yeniden bekliyor."
                    s_fin = None
                cur.execute(
                    """
                    INSERT INTO task_steps (
                        task_id, step_name, step_order, status, started_at, finished_at,
                        duration_ms, input_json, output_json, error_message, metrics_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(task_id, step_name) DO UPDATE SET
                        step_order = excluded.step_order,
                        status = CASE
                            WHEN task_steps.status = 'completed' AND excluded.status != 'completed' THEN task_steps.status
                            ELSE excluded.status
                        END,
                        started_at = COALESCE(excluded.started_at, task_steps.started_at),
                        finished_at = COALESCE(excluded.finished_at, task_steps.finished_at),
                        duration_ms = COALESCE(excluded.duration_ms, task_steps.duration_ms),
                        input_json = excluded.input_json,
                        output_json = CASE
                            WHEN task_steps.status = 'completed' AND excluded.status != 'completed' THEN task_steps.output_json
                            ELSE excluded.output_json
                        END,
                        error_message = excluded.error_message,
                        metrics_json = excluded.metrics_json
                    """,
                    (
                        tid,
                        fs["step_name"],
                        int(fs["step_order"]),
                        s_status,
                        fs.get("started_at"),
                        s_fin,
                        fs.get("duration_ms"),
                        fs.get("input_json") or "{}",
                        fs.get("output_json") or "{}",
                        s_err,
                        fs.get("metrics_json") or "{}",
                    ),
                )
                synced_task_steps += 1

    return {
        "inserted_jobs": inserted_jobs,
        "updated_jobs": updated_jobs,
        "recovered_running_jobs": recovered_running_jobs,
        "job_id_map": {str(k): v for k, v in job_id_map.items()},
        "synced_tasks": synced_tasks,
        "synced_task_steps": synced_task_steps,
        "recovered_running_tasks": recovered_running_tasks,
    }


def _verify_target_profile_before_cutover(
    to_prof: dict[str, Any],
    to_catalog: CatalogModel,
    to_ollama: OllamaModel,
    to_vector_store: VectorStoreService,
    expected_reconciled_docs: list[dict[str, Any]],
    expected_deleted_docs: list[dict[str, Any]],
) -> dict[str, Any]:
    """`embedding-profile.json` güncellenmeden ÖNCE hedef profilin tam sağlık ve digest doğrulamasını yapar."""
    to_db = Path(to_prof["db_path"]).resolve()
    to_qd = Path(to_prof["qdrant_path"]).resolve()
    if not to_db.is_file():
        raise RuntimeError(f"Hedef doğrulama hatası: Hedef SQLite kataloğu bulunamadı ({to_db}).")
    if Path(to_catalog.db_path).resolve() != to_db:
        raise RuntimeError(
            f"Hedef doğrulama hatası: Açılan SQLite yolu ({to_catalog.db_path}) hedef profil ile uyuşmuyor ({to_db})."
        )

    vec_stat = to_vector_store.status()
    if not vec_stat.get("enabled") or vec_stat.get("error_detail"):
        raise RuntimeError(
            f"Hedef doğrulama hatası: Hedef Qdrant koleksiyonuna erişilemiyor ({to_qd}): "
            f"{vec_stat.get('error_detail') or 'Qdrant devre dışı'}"
        )
    if not to_vector_store.collection_exists():
        raise RuntimeError(
            f"Hedef doğrulama hatası: Hedef Qdrant koleksiyonu ('{to_vector_store.collection_name}') "
            f"mevcut değil veya okunamıyor ({to_qd})."
        )
    if Path(str(vec_stat.get("location") or "")).resolve() != to_qd:
        raise RuntimeError(
            f"Hedef doğrulama hatası: Açılan Qdrant dizini ({vec_stat.get('location')}) hedef profil ile uyuşmuyor ({to_qd})."
        )
    actual_col = str(vec_stat.get("collection_name") or "")
    expected_col = str(to_prof.get("collection_name") or "")
    if not _collections_match(expected_col, actual_col):
        raise RuntimeError(
            f"Hedef doğrulama hatası: Açılan Qdrant koleksiyonu ('{actual_col}') hedef profil koleksiyonu ('{expected_col}') ile uyuşmuyor."
        )

    # Canlı Ollama erişilebilirliği ve digest kontrolü
    if not to_ollama.is_available():
        raise RuntimeError(
            f"Hedef doğrulama hatası: Ollama servisi kapalı veya erişilemez durumda ({to_ollama.base_url}); "
            f"hedef profil ('{to_prof['profile_name']}') canlı model doğrulaması yapılamadan etkinleştirilemez."
        )
    live_digest = to_ollama.get_live_embedding_digest(force_refresh=True)
    if not live_digest:
        raise RuntimeError(
            f"Hedef doğrulama hatası: Hedef embedding modeli ('{to_prof['embedding_model']}') için canlı Ollama "
            f"model_digest okunamadı; hedef profil etkinleştirilemez."
        )

    expected_digest = str(to_prof.get("model_digest") or "").strip() or None
    cat_digest = to_catalog.get_recorded_embedding_digest()
    col_digest = to_vector_store.collection_model_digest()

    if expected_digest and str(live_digest).strip() != expected_digest:
        raise RuntimeError(
            f"Hedef doğrulama hatası: Canlı Ollama model_digest ('{live_digest}') hedef profil beklentisiyle "
            f"('{expected_digest}') uyuşmuyor."
        )
    if expected_digest and cat_digest and str(cat_digest).strip() != expected_digest:
        raise RuntimeError(
            f"Hedef doğrulama hatası: Hedef SQLite katalog digest ('{cat_digest}') profil beklentisiyle "
            f"('{expected_digest}') uyuşmuyor."
        )
    if expected_digest and col_digest and str(col_digest).strip() != expected_digest:
        raise RuntimeError(
            f"Hedef doğrulama hatası: Hedef Qdrant koleksiyon digest ('{col_digest}') profil beklentisiyle "
            f"('{expected_digest}') uyuşmuyor."
        )
    if cat_digest and str(cat_digest).strip() != str(live_digest).strip():
        raise RuntimeError(
            f"Hedef doğrulama hatası: Hedef SQLite katalog digest ('{cat_digest}') canlı Ollama digest ('{live_digest}') ile uyuşmuyor."
        )
    if col_digest and str(col_digest).strip() != str(live_digest).strip():
        raise RuntimeError(
            f"Hedef doğrulama hatası: Hedef Qdrant koleksiyon digest ('{col_digest}') canlı Ollama digest ('{live_digest}') ile uyuşmuyor."
        )

    expected_dim = int(to_prof.get("expected_dim") or 768)
    actual_dim = vec_stat.get("vector_dim")
    if actual_dim is not None and int(actual_dim) != expected_dim:
        raise RuntimeError(
            f"Hedef doğrulama hatası: Hedef Qdrant vektör boyutu ({actual_dim}) beklenen boyutla ({expected_dim}) uyuşmuyor."
        )

    to_vector_store.validate_model_compatibility(
        incoming_model=to_prof["embedding_model"],
        vector_dim=expected_dim,
        require_dense=OllamaModel.is_embeddinggemma2_model(to_prof["embedding_model"]),
        allow_recreate=False,
        incoming_digest=live_digest,
        catalog_digest=cat_digest,
    )

    # Aktarılan ve silinen belgelerin hedef katalogda beklenen durumda olduğunu doğrula
    for rdoc in expected_reconciled_docs:
        tdid = int(rdoc["target_doc_id"])
        row = to_catalog._conn.execute("SELECT id, is_deleted FROM documents WHERE id = ?", (tdid,)).fetchone()
        if row is None:
            raise RuntimeError(f"Hedef doğrulama hatası: Uzlaştırılan belge (doc_id={tdid}) hedef katalogda bulunamadı.")
        for cver in rdoc.get("copied_versions", []):
            tvid = int(cver["to_version_id"])
            vrow = to_catalog._conn.execute(
                "SELECT id, version_number, sha256 FROM document_versions WHERE id = ? AND doc_id = ?",
                (tvid, tdid),
            ).fetchone()
            if vrow is None:
                raise RuntimeError(
                    f"Hedef doğrulama hatası: Uzlaştırılan belge sürümü (doc_id={tdid}, version_id={tvid}) hedef katalogda bulunamadı."
                )

    for ddoc in expected_deleted_docs:
        tdid = int(ddoc["target_doc_id"])
        row = to_catalog._conn.execute("SELECT is_deleted FROM documents WHERE id = ?", (tdid,)).fetchone()
        if row is not None and int(row["is_deleted"] or 0) != 1:
            raise RuntimeError(f"Hedef doğrulama hatası: Silinen belge (doc_id={tdid}) hedef katalogda hâlâ aktif görünüyor.")

    return {
        "pre_cutover_verified": True,
        "target_profile": to_prof["profile_name"],
        "db_path": str(to_db),
        "qdrant_path": str(to_qd),
        "collection_name": actual_col,
        "embedding_model": to_prof["embedding_model"],
        "vector_dim": actual_dim or expected_dim,
        "expected_model_digest": expected_digest,
        "live_ollama_digest": live_digest,
        "catalog_recorded_digest": cat_digest,
        "collection_model_digest": col_digest,
        "total_points": vec_stat.get("total_points"),
        "active_documents": len(to_catalog.get_all_documents()),
    }


def _listener_is_closed(obj: Any) -> bool:
    if bool(getattr(obj, "_closed", False)):
        return True
    eng = getattr(obj, "engine", obj)
    if bool(getattr(eng, "_closed", False)):
        return True
    cat = getattr(eng, "catalog", None)
    if cat is not None:
        if bool(getattr(cat, "_is_closed", False)):
            return True
        conn = getattr(cat, "_conn", None)
        if conn is not None and bool(getattr(conn, "_closed", False)):
            return True
    return False


def _listener_matches_profile_path(obj: Any, target_cfg: Path) -> bool:
    eng = getattr(obj, "engine", obj)
    rp = getattr(eng, "runtime_profile", None)
    pname = str(rp.get("profile_name") or "") if isinstance(rp, dict) else ""
    if pname in {"custom", "memory"}:
        return False
    raw_pf: Any = rp.get("profile_file") if isinstance(rp, dict) else None
    if not raw_pf:
        cat = getattr(eng, "catalog", None)
        raw_pf = getattr(cat, "_bound_profile_file", None)
    if not raw_pf:
        return False
    try:
        return Path(str(raw_pf)).resolve() == target_cfg
    except Exception:
        return False


def _reload_registered_runtime_instances(profile_path: Path) -> list[dict[str, Any]]:
    reloaded: list[dict[str, Any]] = []
    target_cfg = Path(profile_path).resolve()
    with _LISTENERS_LOCK:
        alive_refs: list[weakref.ref[Any]] = []
        listeners: list[Any] = []
        for ref in _RUNTIME_LISTENERS:
            obj = ref()
            if obj is not None and not _listener_is_closed(obj):
                alive_refs.append(ref)
                listeners.append(obj)
        _RUNTIME_LISTENERS[:] = alive_refs

    wrapper_listeners: list[Any] = []
    direct_listeners: list[Any] = []
    for obj in listeners:
        if getattr(obj, "engine", None) is not None:
            wrapper_listeners.append(obj)
        else:
            direct_listeners.append(obj)

    reloaded_engines: set[int] = set()
    for obj in (*wrapper_listeners, *direct_listeners):
        if _listener_is_closed(obj) or not _listener_matches_profile_path(obj, target_cfg):
            continue
        owned_engine = getattr(obj, "engine", None)
        if owned_engine is None and id(obj) in reloaded_engines:
            continue
        reload_fn = getattr(obj, "reload_runtime_profile", None)
        if callable(reload_fn):
            info = reload_fn(profile_path=profile_path)
            if owned_engine is not None:
                reloaded_engines.add(id(owned_engine))
            else:
                reloaded_engines.add(id(obj))
            if isinstance(info, dict):
                reloaded.append(info)
    return reloaded


def _resolve_profile_cfg_path(profile_path: Optional[Path | str] = None) -> Path:
    if profile_path:
        return Path(profile_path).resolve()
    env_p = os.getenv("ISTANBULZEMIN_PROFILE_PATH", "").strip()
    return Path(env_p).resolve() if env_p else DEFAULT_PROFILE_PATH


def atomic_update_active_profile(target_profile: str, profile_path: Optional[Path | str] = None) -> dict[str, Any]:
    """`embedding-profile.json` içindeki `active_profile` alanını geçici dosya + `os.replace` ile atomik günceller."""
    cfg_path = _resolve_profile_cfg_path(profile_path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Profil yapılandırma dosyası bulunamadı: {cfg_path}")

    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    profiles = data.get("profiles") if isinstance(data.get("profiles"), dict) else {}
    if target_profile not in profiles:
        raise ValueError(f"Hedef profil '{target_profile}' bulunamadı. Mevcut profiller: {sorted(profiles.keys())}")

    previous_profile = data.get("active_profile")
    data["active_profile"] = target_profile
    tmp_path = cfg_path.with_suffix(".json.tmp")
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp_path.write_text(rendered, encoding="utf-8")
    os.replace(str(tmp_path), str(cfg_path))
    return {
        "profile_file": str(cfg_path),
        "previous_profile": previous_profile,
        "active_profile": target_profile,
    }


def switch_embedding_profile(
    to_profile: str,
    from_profile: Optional[str] = None,
    profile_path: Optional[Path | str] = None,
    reconcile_writes: bool = True,
    use_remote_if_available: bool = True,
    verify_runtime: bool = True,
    writer_wait_sec: float = 0.0,
    hold_gate_on_post_cutover_error: bool = False,
    _after_divergence_hook: Optional[Callable[[], None]] = None,
    _after_profile_write_hook: Optional[Callable[[], None]] = None,
) -> dict[str, Any]:
    """İki embedding profili arasında veri kaybı olmadan, yazıcı kapılı ve ön-doğrulamalı geçiş/rollback yapar."""
    cfg_path = _resolve_profile_cfg_path(profile_path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Profil yapılandırma dosyası bulunamadı: {cfg_path}")

    switch_lock_path = Path(str(cfg_path) + ".switch.lock")

    with _acquire_exclusive_os_lock(switch_lock_path, non_blocking=True):
        raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        current_active = str(from_profile or raw_cfg.get("active_profile") or "").strip()
        if not current_active:
            raise ValueError("Kaynak (aktif) profil belirlenemedi.")

        from_prof = resolve_runtime_profile(profile_name=current_active, profile_path=cfg_path)
        to_prof = resolve_runtime_profile(profile_name=to_profile, profile_path=cfg_path)

        from_db = Path(from_prof["db_path"]).resolve()
        to_db = Path(to_prof["db_path"]).resolve()

        with _write_gate_guard(
            [from_db, to_db],
            from_profile=current_active,
            to_profile=to_profile,
            writer_wait_sec=writer_wait_sec,
        ) as gate_state:
            # 1. Kapı kapandıktan sonra içeride kalan yazma işlemlerinin bitmesini bekle
            _check_sqlite_writable_and_drain(from_db)
            _check_sqlite_writable_and_drain(to_db)

            from_catalog = CatalogModel(from_db)
            to_catalog = CatalogModel(to_db)
            to_has_active_chunks = (
                to_catalog._conn.execute(
                    """
                    SELECT 1 FROM chunks c
                    JOIN document_versions v ON v.id = c.version_id AND v.is_active = 1
                    JOIN documents d ON d.id = c.doc_id AND d.is_deleted = 0
                    LIMIT 1
                    """
                ).fetchone()
                is not None
            )
            to_qd = Path(to_prof["qdrant_path"]).resolve()
            if verify_runtime and to_has_active_chunks and not os.environ.get("ISTANBULZEMIN_QDRANT_URL"):
                if not to_qd.exists():
                    to_catalog.close()
                    from_catalog.close()
                    raise RuntimeError(
                        f"Hedef doğrulama hatası: Hedef Qdrant dizini mevcut değil veya erişilemiyor ({to_qd}); "
                        f"katalogda aktif parçalar varken boş/yeni Qdrant hedefine geçiş yapılamaz."
                    )

            to_ollama = OllamaModel(
                embedding_model=to_prof["embedding_model"],
                expected_model_digest=to_prof.get("model_digest"),
            )
            to_vector_store = VectorStoreService(
                db_path=to_db,
                qdrant_path=to_prof["qdrant_path"],
                collection_name=to_prof["collection_name"],
                embedding_model=to_prof["embedding_model"],
                expected_model_digest=to_prof.get("model_digest"),
            )

            reconciled_docs: list[dict[str, Any]] = []
            reconciled_deletions: list[dict[str, Any]] = []
            chat_reconcile = {"copied_sessions": 0, "copied_messages": 0, "remapped_citations": 0}
            jobs_tasks_reconcile: dict[str, Any] = {
                "inserted_jobs": 0,
                "updated_jobs": 0,
                "recovered_running_jobs": 0,
                "job_id_map": {},
                "synced_tasks": 0,
                "synced_task_steps": 0,
                "recovered_running_tasks": 0,
            }
            id_maps: dict[str, dict[int, int]] = {
                "doc": {},
                "version": {},
                "section": {},
                "chunk": {},
                "section_profile": {},
                "document_profile": {},
                "fact": {},
            }
            pre_cutover_check: Optional[dict[str, Any]] = None

            try:
                if verify_runtime:
                    if not to_vector_store.enabled or to_vector_store.error_detail:
                        raise RuntimeError(
                            f"Hedef doğrulama hatası: Hedef Qdrant deposuna erişilemiyor ({to_qd}): "
                            f"{to_vector_store.error_detail or 'Qdrant devre dışı'}"
                        )
                    if to_has_active_chunks and (
                        not to_vector_store.collection_exists() or to_vector_store.total_points() <= 0
                    ):
                        raise RuntimeError(
                            f"Hedef doğrulama hatası: Hedef Qdrant koleksiyonu ('{to_prof['collection_name']}') "
                            f"mevcut değil veya boş ({to_qd})."
                        )
                    if to_has_active_chunks and not _collections_match(
                        to_prof.get("collection_name"), to_vector_store.collection_name
                    ):
                        raise RuntimeError(
                            f"Hedef doğrulama hatası: Açılan Qdrant koleksiyonu ('{to_vector_store.collection_name}') "
                            f"hedef profil koleksiyonu ('{to_prof['collection_name']}') ile uyuşmuyor."
                        )

                divergence = inspect_catalog_divergence(from_catalog, to_catalog)
                if callable(_after_divergence_hook):
                    _after_divergence_hook()

                if divergence["has_conflicts"]:
                    raise ProfileSwitchConflictError(
                        f"Kaynak ('{current_active}') ve hedef ('{to_profile}') kataloglar arasında otomatik "
                        f"birleştirilemeyen çatışma tespit edildi: {json.dumps(divergence['conflicts'], ensure_ascii=False)}"
                    )

                id_maps = _build_existing_id_maps(from_catalog, to_catalog)

                if reconcile_writes and divergence["has_changes"] and from_db != to_db:
                    for item in divergence["added_documents"]:
                        res = _copy_and_reembed_document_versions(
                            from_catalog=from_catalog,
                            to_catalog=to_catalog,
                            from_doc_id=int(item["from_doc_id"]),
                            to_doc_id=None,
                            target_ollama=to_ollama,
                            target_vector_store=to_vector_store,
                            id_maps=id_maps,
                            use_remote_if_available=use_remote_if_available,
                        )
                        reconciled_docs.append({"action": "added", **res})

                    for item in divergence["updated_documents"]:
                        res = _copy_and_reembed_document_versions(
                            from_catalog=from_catalog,
                            to_catalog=to_catalog,
                            from_doc_id=int(item["from_doc_id"]),
                            to_doc_id=int(item["to_doc_id"]),
                            target_ollama=to_ollama,
                            target_vector_store=to_vector_store,
                            id_maps=id_maps,
                            use_remote_if_available=use_remote_if_available,
                        )
                        reconciled_docs.append({"action": "updated", **res})

                    for item in divergence["restored_documents"]:
                        if not any(d.get("file_path") == item["file_path"] for d in divergence["updated_documents"]):
                            res = _copy_and_reembed_document_versions(
                                from_catalog=from_catalog,
                                to_catalog=to_catalog,
                                from_doc_id=int(item["from_doc_id"]),
                                to_doc_id=int(item["to_doc_id"]),
                                target_ollama=to_ollama,
                                target_vector_store=to_vector_store,
                                id_maps=id_maps,
                                use_remote_if_available=use_remote_if_available,
                            )
                            reconciled_docs.append({"action": "restored", **res})

                    for item in divergence["deleted_documents"]:
                        target_doc_id = int(item["to_doc_id"])
                        with _bypass_write_gate():
                            removed = to_catalog.remove_document(target_doc_id)
                        if to_vector_store.enabled:
                            to_vector_store.delete_by_doc(target_doc_id)
                        reconciled_deletions.append(
                            {
                                "file_path": item["file_path"],
                                "file_name": item["file_name"],
                                "target_doc_id": target_doc_id,
                                "removed": removed,
                            }
                        )

                    jobs_tasks_reconcile = _reconcile_processing_jobs_and_tasks(
                        from_catalog=from_catalog,
                        to_catalog=to_catalog,
                        id_maps=id_maps,
                        target_embedding_model=to_prof["embedding_model"],
                    )
                    chat_reconcile = _reconcile_chat_history(from_catalog, to_catalog, id_maps=id_maps)

                # 2. `embedding-profile.json` güncellenmeden ÖNCE hedef doğrulaması
                if verify_runtime:
                    pre_cutover_check = _verify_target_profile_before_cutover(
                        to_prof=to_prof,
                        to_catalog=to_catalog,
                        to_ollama=to_ollama,
                        to_vector_store=to_vector_store,
                        expected_reconciled_docs=reconciled_docs,
                        expected_deleted_docs=reconciled_deletions,
                    )
            finally:
                to_vector_store.close()
                to_catalog.close()
                from_catalog.close()

            # 3. Hedef doğrulandıktan sonra atomik profil kesimi
            file_update = atomic_update_active_profile(to_profile, profile_path=cfg_path)

            runtime_verification: Optional[dict[str, Any]] = None
            reloaded_instances: list[dict[str, Any]] = []
            try:
                if callable(_after_profile_write_hook):
                    _after_profile_write_hook()

                reloaded_instances = _reload_registered_runtime_instances(cfg_path)

                if verify_runtime:
                    verified_prof = resolve_runtime_profile(profile_path=cfg_path)
                    ver_cat = CatalogModel(verified_prof["db_path"])
                    ver_vec = VectorStoreService(
                        db_path=verified_prof["db_path"],
                        qdrant_path=verified_prof["qdrant_path"],
                        collection_name=verified_prof["collection_name"],
                        embedding_model=verified_prof["embedding_model"],
                        expected_model_digest=verified_prof.get("model_digest"),
                    )
                    try:
                        vec_stat = ver_vec.status()
                        runtime_verification = {
                            "active_profile": verified_prof["profile_name"],
                            "db_path": str(verified_prof["db_path"]),
                            "qdrant_path": str(verified_prof["qdrant_path"]),
                            "collection_name": vec_stat.get("collection_name"),
                            "embedding_model": verified_prof["embedding_model"],
                            "expected_model_digest": verified_prof.get("model_digest"),
                            "collection_model_digest": ver_vec.collection_model_digest(),
                            "catalog_recorded_digest": ver_cat.get_recorded_embedding_digest(),
                            "total_points": vec_stat.get("total_points"),
                            "active_documents": len(ver_cat.get_all_documents()),
                            "reloaded_runtime_instances": len(reloaded_instances),
                            "verified_ok": (
                                verified_prof["profile_name"] == to_profile
                                and Path(verified_prof["db_path"]).resolve() == to_db.resolve()
                                and bool(vec_stat.get("enabled"))
                            ),
                        }
                        if not runtime_verification["verified_ok"]:
                            raise RuntimeError(
                                f"Kesim sonrası çalışma zamanı doğrulaması başarısız: {json.dumps(runtime_verification, ensure_ascii=False)}"
                            )
                    finally:
                        ver_vec.close()
                        ver_cat.close()
            except BaseException as exc:
                # Kesim sonrasında veya süreç yeniden yüklemesinde hata olursa kaynak profile geri dön
                try:
                    atomic_update_active_profile(current_active, profile_path=cfg_path)
                    _reload_registered_runtime_instances(cfg_path)
                except Exception:
                    pass
                if hold_gate_on_post_cutover_error:
                    gate_state["hold_gate_open_on_exit"] = True
                    gate_state["hold_error"] = str(exc)
                raise

            serializable_id_maps = {
                k: {str(old_id): new_id for old_id, new_id in v.items()}
                for k, v in id_maps.items()
            }

            return {
                "switched_at": datetime.now(timezone.utc).isoformat(),
                "from_profile": current_active,
                "to_profile": to_profile,
                "divergence": divergence,
                "reconciled_documents": reconciled_docs,
                "reconciled_deletions": reconciled_deletions,
                "reconciled_chats": chat_reconcile,
                "reconciled_jobs_and_tasks": jobs_tasks_reconcile,
                "id_mappings": serializable_id_maps,
                "pre_cutover_verification": pre_cutover_check,
                "profile_file_update": file_update,
                "runtime_verification": runtime_verification,
            }
