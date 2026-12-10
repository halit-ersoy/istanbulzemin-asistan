"""One local, transactional ingestion pipeline for disk and network sources."""
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
import inspect
import json
import os
import threading
from typing import Any, Callable, Optional

from models.schemas import (
    ArchiveInventoryReport,
    ConfidentialityLevel,
    ExtractionResult,
    FileHealthStatus,
    FileInventoryRecord,
    JobStatus,
    JobType,
    ProcessingJobRecord,
)
from models.filesystem_model import FilesystemModel
from models.ollama_model import OllamaModel, OperationPausedError
from services.document_structure_service import DocumentStructureService
from services.document_profile_service import DocumentProfileService

PIPELINE_VERSION = "phase012-source-v4"

_FILE_LOCKS_GUARD = threading.Lock()
_FILE_LOCKS: dict[tuple[str, str], threading.RLock] = {}


def _get_file_lock(catalog: Any, path: Path) -> threading.RLock:
    db_key = str(getattr(catalog, "db_path", id(catalog)))
    path_key = str(path.resolve()).lower()
    key = (db_key, path_key)
    with _FILE_LOCKS_GUARD:
        lock = _FILE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _FILE_LOCKS[key] = lock
        return lock


class IngestionService:
    def __init__(self, catalog, security_policy, filesystem=None, structure=None,
                 ollama=None, build_profiles=True, structural=True, vector_store=None):
        self.catalog = catalog
        self.policy = security_policy
        self.filesystem = filesystem or FilesystemModel(security_policy)
        self.structure = structure or DocumentStructureService()
        self.ollama = ollama or OllamaModel()
        self.profiles = DocumentProfileService(catalog, ollama=self.ollama)
        self.build_profiles = build_profiles
        self.structural = structural
        self.vector_store = vector_store

    @staticmethod
    def _accepts_kwarg(fn: Any, kw: str) -> bool:
        try:
            sig = inspect.signature(fn)
            return kw in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            return False

    def _collect_doc_points(
        self,
        doc_id: int,
        version_id: int,
        confidentiality: str,
        embedding_model_label: str,
        *,
        is_active: bool = True,
    ) -> list[dict[str, Any]]:
        points = []
        chunk_rows = self.catalog._conn.execute(
            "SELECT id, section_id, page_number, embedding_json, embedding_model FROM chunks WHERE doc_id = ? AND version_id = ?",
            (doc_id, version_id),
        ).fetchall()
        for r in chunk_rows:
            if not r["embedding_json"]:
                continue
            mdl = r["embedding_model"] or embedding_model_label
            points.append({
                "level": 3,
                "record_id": int(r["id"]),
                "doc_id": doc_id,
                "version_id": version_id,
                "is_active": is_active,
                "vector": json.loads(r["embedding_json"]),
                "embedding_model": mdl,
                "payload": {
                    "chunk_id": int(r["id"]),
                    "section_id": r["section_id"] or "",
                    "page_number": r["page_number"],
                    "confidentiality": confidentiality,
                    "analysis_state": "indexed",
                },
            })
        sec_rows = self.catalog._conn.execute(
            "SELECT id, section_id, page_start, analysis_state, embedding_json, embedding_model FROM section_profiles WHERE doc_id = ? AND version_id = ?",
            (doc_id, version_id),
        ).fetchall()
        for r in sec_rows:
            if not r["embedding_json"]:
                continue
            mdl = r["embedding_model"] or embedding_model_label
            points.append({
                "level": 2,
                "record_id": int(r["id"]),
                "doc_id": doc_id,
                "version_id": version_id,
                "is_active": is_active,
                "vector": json.loads(r["embedding_json"]),
                "embedding_model": mdl,
                "payload": {
                    "section_id": r["section_id"] or "",
                    "page_number": r["page_start"],
                    "confidentiality": confidentiality,
                    "analysis_state": r["analysis_state"] or "draft",
                },
            })
        doc_rows = self.catalog._conn.execute(
            "SELECT id, analysis_state, embedding_json, embedding_model FROM document_profiles WHERE doc_id = ? AND version_id = ?",
            (doc_id, version_id),
        ).fetchall()
        for r in doc_rows:
            if not r["embedding_json"]:
                continue
            mdl = r["embedding_model"] or embedding_model_label
            points.append({
                "level": 1,
                "record_id": int(r["id"]),
                "doc_id": doc_id,
                "version_id": version_id,
                "is_active": is_active,
                "vector": json.loads(r["embedding_json"]),
                "embedding_model": mdl,
                "payload": {
                    "confidentiality": confidentiality,
                    "analysis_state": r["analysis_state"] or "draft",
                },
            })
        return points

    def _call_activate_doc_version(
        self,
        doc_id: int,
        version_id: int,
        *,
        expected_count: Optional[int] = None,
    ) -> None:
        fn = getattr(self.vector_store, "activate_doc_version", None)
        if fn is None:
            return
        try:
            sig = inspect.signature(fn)
            supports_expected = (
                "expected_count" in sig.parameters
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            )
        except (TypeError, ValueError):
            supports_expected = False
        if supports_expected:
            fn(doc_id, version_id, expected_count=expected_count)
        else:
            fn(doc_id, version_id)

    def _stage_doc_to_vector_store(
        self,
        doc_id: int,
        version_id: int,
        confidentiality: str,
        embedding_model_label: str,
        *,
        require_vector_sync: bool = False,
        live_digest: Optional[str] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        stage_as_inactive: bool = True,
        defer_catalog_writes: bool = False,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """Yeni sürüm noktalarını sürüme özel kimlikle hazırlar ve doğrular; eski sürümü hemen silmez."""
        if cancel_check is not None and cancel_check():
            raise OperationPausedError("Vektör hazırlığı kullanıcı tarafından duraklatıldı.")
        points = self._collect_doc_points(
            doc_id,
            version_id,
            confidentiality,
            embedding_model_label,
            is_active=not stage_as_inactive,
        )
        expected_count = len(points)
        if self.vector_store is not None and getattr(self.vector_store, "is_warming_up", lambda: False)():
            self.vector_store.ensure_ready()
        if not self.vector_store or not self.vector_store.enabled:
            err_msg = (
                getattr(self.vector_store, "error_detail", None)
                or "Qdrant vektör deposu erişilemiyor veya devre dışı."
            )
            if require_vector_sync and expected_count > 0:
                raise RuntimeError(err_msg)
            vstat = "failed" if expected_count > 0 else "not_applicable"
            verr = err_msg if expected_count > 0 else None
            if not defer_catalog_writes and hasattr(self.catalog, "record_document_vector_status"):
                self.catalog.record_document_vector_status(
                    doc_id,
                    version_id,
                    vector_status=vstat,
                    vector_model=embedding_model_label if embedding_model_label != "stored" else None,
                    points_expected=expected_count,
                    points_written=0,
                    vector_error=verr,
                )
            return {
                "vector_status": vstat,
                "desired_vector_status": vstat,
                "vector_model": embedding_model_label if embedding_model_label != "stored" else None,
                "expected_points": expected_count,
                "points_expected": expected_count,
                "written_points": 0,
                "points_written": 0,
                "error": verr,
                "vector_error": verr,
                "activation_pending": False,
                "cleanup_pending": False,
                "_defer_enqueue_cleanup": bool(defer_catalog_writes),
                "enqueue_cleanup_job": False,
            }

        if not points:
            if not defer_catalog_writes:
                if hasattr(self.catalog, "enqueue_vector_cleanup_job"):
                    self.catalog.enqueue_vector_cleanup_job(
                        doc_id,
                        version_id,
                        phase="activate" if stage_as_inactive else "cleanup",
                        desired_vector_status="not_applicable",
                    )
                if hasattr(self.catalog, "record_document_vector_status"):
                    self.catalog.record_document_vector_status(
                        doc_id,
                        version_id,
                        vector_status="not_applicable",
                        points_expected=0,
                        points_written=0,
                        vector_error=None,
                    )
                if not stage_as_inactive and hasattr(self.catalog, "mark_document_vector_activated"):
                    self.catalog.mark_document_vector_activated(
                        doc_id,
                        version_id,
                        vector_status="not_applicable",
                        vector_error=None,
                    )
            return {
                "vector_status": "not_applicable",
                "desired_vector_status": "not_applicable",
                "expected_points": 0,
                "points_expected": 0,
                "written_points": 0,
                "points_written": 0,
                "error": None,
                "vector_error": None,
                "activation_pending": bool(stage_as_inactive),
                "cleanup_pending": True,
                "_defer_enqueue_cleanup": bool(defer_catalog_writes),
                "enqueue_cleanup_job": True,
                "_cleanup_phase": "activate" if stage_as_inactive else "cleanup",
            }

        dimensions = {len(p["vector"]) for p in points}
        if len(dimensions) != 1:
            raise RuntimeError("Belgenin vektör boyutları tutarsız; yeniden vektör indeksleme gerekli.")
        vec_dim = next(iter(dimensions))
        current_dim = self.vector_store.collection_dim()
        if current_dim and current_dim not in dimensions and self.vector_store.total_points() > 0:
            raise RuntimeError("Vektör modeli/boyutu değişmiş; mevcut indeks korunuyor. Kontrollü yeniden vektör indeksleme gerekli.")

        if cancel_check is not None and cancel_check():
            raise OperationPausedError("Qdrant vektör yazımı kullanıcı tarafından duraklatıldı.")
        upsert_kwargs: dict[str, Any] = {
            "batch_size": 16 if cancel_check is not None else 32,
            "progress_callback": progress_callback,
        }
        if cancel_check is not None and self._accepts_kwarg(self.vector_store.upsert_points, "cancel_check"):
            upsert_kwargs["cancel_check"] = cancel_check
        written = self.vector_store.upsert_points(points, **upsert_kwargs)
        if cancel_check is not None and cancel_check():
            raise OperationPausedError("Qdrant vektör yazımı kullanıcı tarafından duraklatıldı.")
        if written != len(points):
            raise RuntimeError(f"Vektör yazımı eksik: {written}/{len(points)}; yeniden tarama ile tekrar deneyin.")
        if hasattr(self.vector_store, "verify_doc_version_points"):
            if not self.vector_store.verify_doc_version_points(doc_id, version_id, len(points)):
                raise RuntimeError(
                    f"Vektör doğrulaması eksik (doc={doc_id}, ver={version_id}); önceki sürüm korunuyor."
                )

        eff_model = str(embedding_model_label or "").strip()
        if eff_model == "stored":
            eff_model = str(self.vector_store.collection_embedding_model() or self.ollama.embedding_model or "")
        is_hash = eff_model.startswith("deterministic-hash-")
        exp_model = getattr(self.vector_store, "expected_embedding_model", None) or getattr(self.ollama, "embedding_model", None)
        if is_hash and exp_model and not str(exp_model).startswith("deterministic-hash-"):
            desired_status = "hash_fallback"
            vec_err = f"Yoğun model ({exp_model}) yerine deterministik hash vektörü kullanıldı."
        else:
            desired_status = "synced"
            vec_err = None
        eff_digest = (
            live_digest
            or self.vector_store.collection_model_digest()
            or getattr(self.vector_store, "expected_model_digest", None)
        )

        recorded_status = "activation_pending" if stage_as_inactive else desired_status
        if not defer_catalog_writes:
            if hasattr(self.catalog, "enqueue_vector_cleanup_job"):
                self.catalog.enqueue_vector_cleanup_job(
                    doc_id,
                    version_id,
                    phase="activate" if stage_as_inactive else "cleanup",
                    desired_vector_status=desired_status,
                )

            if hasattr(self.catalog, "record_document_vector_status"):
                self.catalog.record_document_vector_status(
                    doc_id,
                    version_id,
                    vector_status=recorded_status,
                    vector_model=eff_model or None,
                    vector_dim=vec_dim,
                    vector_digest=eff_digest,
                    points_expected=len(points),
                    points_written=written,
                    vector_error=vec_err,
                )
            if not stage_as_inactive and hasattr(self.catalog, "mark_document_vector_activated"):
                self.catalog.mark_document_vector_activated(
                    doc_id,
                    version_id,
                    vector_status=desired_status,
                    vector_error=vec_err,
                )
        return {
            "vector_status": recorded_status,
            "desired_vector_status": desired_status,
            "vector_model": eff_model or None,
            "vector_dim": vec_dim,
            "vector_digest": eff_digest,
            "expected_points": len(points),
            "points_expected": len(points),
            "written_points": written,
            "points_written": written,
            "error": vec_err,
            "vector_error": vec_err,
            "activation_pending": bool(stage_as_inactive),
            "cleanup_pending": True,
            "_defer_enqueue_cleanup": bool(defer_catalog_writes),
            "enqueue_cleanup_job": True,
            "_cleanup_phase": "activate" if stage_as_inactive else "cleanup",
        }

    def run_pending_vector_cleanups(
        self,
        *,
        doc_id: Optional[int] = None,
        limit: int = 200,
        due_only: bool = False,
    ) -> dict[str, Any]:
        """SQLite'a kalıcı yayımlanmış sürümler için bekleyen Qdrant etkinleştirme, eski sürüm ve yarım staging temizlik işlerini yürütür."""
        staged_res: dict[str, Any] = {"cleaned": 0, "failed": 0, "pending": 0, "errors": []}
        if hasattr(self.catalog, "run_pending_staged_vector_cleanups"):
            staged_res = self.catalog.run_pending_staged_vector_cleanups(
                self.vector_store,
                doc_id=doc_id,
                limit=limit,
                due_only=due_only,
            )

        if not hasattr(self.catalog, "list_pending_vector_cleanup_jobs"):
            return {
                "cleaned": int(staged_res.get("cleaned") or 0),
                "staged_vectors_cleaned": int(staged_res.get("cleaned") or 0),
                "activated": 0,
                "failed": int(staged_res.get("failed") or 0),
                "pending": int(staged_res.get("pending") or 0),
                "errors": list(staged_res.get("errors") or []),
            }
        if self.vector_store is not None and getattr(self.vector_store, "is_warming_up", lambda: False)():
            self.vector_store.ensure_ready()
        if not self.vector_store or not self.vector_store.enabled:
            pending = self.catalog.list_pending_vector_cleanup_jobs(doc_id=doc_id, limit=limit, due_only=due_only)
            return {
                "cleaned": 0,
                "staged_vectors_cleaned": 0,
                "activated": 0,
                "failed": 0,
                "pending": len(pending) + int(staged_res.get("pending") or 0),
                "errors": list(staged_res.get("errors") or []),
            }

        jobs = self.catalog.list_pending_vector_cleanup_jobs(doc_id=doc_id, limit=limit, due_only=due_only)
        cleaned = int(staged_res.get("cleaned") or 0)
        activated = 0
        failed = int(staged_res.get("failed") or 0)
        errors: list[str] = list(staged_res.get("errors") or [])
        for job in jobs:
            jid = int(job["id"])
            jd_id = int(job["doc_id"])
            keep_vid = int(job["keep_version_id"])
            needs_activate = False
            sqlite_published = False
            eff_vid = keep_vid
            try:
                doc_row = self.catalog._conn.execute(
                    "SELECT is_deleted, searchable_version_id, vector_status, vector_points_expected FROM documents WHERE id = ?",
                    (jd_id,),
                ).fetchone()
                if not doc_row or int(doc_row["is_deleted"] or 0) == 1:
                    self.vector_store.delete_by_doc(jd_id)
                    self.catalog.mark_vector_cleanup_job_done(jid)
                    cleaned += 1
                    continue

                active_ver = self.catalog.get_active_document_version(jd_id)
                eff_vid = int(active_ver["id"]) if active_ver else keep_vid
                desired_status = str(job.get("desired_vector_status") or "synced")
                exp_pts = int((active_ver or {}).get("vector_points_expected") or doc_row["vector_points_expected"] or 0)
                if exp_pts <= 0 and desired_status == "synced":
                    # Not indexable or 0 vectors
                    desired_status = str((active_ver or {}).get("vector_status") or "synced")
                    if desired_status == "activation_pending":
                        desired_status = "synced"
                ver_err = None
                if desired_status == "hash_fallback":
                    exp_mdl = getattr(self.vector_store, "expected_embedding_model", None) or getattr(self.ollama, "embedding_model", None)
                    ver_err = f"Yoğun model ({exp_mdl}) yerine deterministik hash vektörü kullanıldı." if exp_mdl else "Deterministik hash vektörü kullanıldı."

                needs_activate = (
                    str(job.get("phase") or "activate") == "activate"
                    or job.get("activated_at") is None
                    or doc_row["searchable_version_id"] is None
                    or int(doc_row["searchable_version_id"]) != eff_vid
                    or str(doc_row["vector_status"] or "") == "activation_pending"
                )
                sqlite_published = not needs_activate
                if needs_activate and hasattr(self.vector_store, "activate_doc_version"):
                    self._call_activate_doc_version(jd_id, eff_vid, expected_count=exp_pts)
                if needs_activate:
                    if hasattr(self.catalog, "mark_document_vector_activated"):
                        self.catalog.mark_document_vector_activated(
                            jd_id,
                            eff_vid,
                            vector_status=desired_status,
                            vector_error=ver_err,
                        )
                    sqlite_published = True
                    if hasattr(self.catalog, "mark_vector_cleanup_job_activated"):
                        try:
                            self.catalog.mark_vector_cleanup_job_activated(jd_id, eff_vid)
                        except Exception:
                            pass
                    activated += 1

                if not sqlite_published:
                    raise RuntimeError("Aranabilir sürüm SQLite kataloğuna kalıcı olarak yayımlanamadı.")
                self.vector_store.delete_obsolete_doc_versions(jd_id, eff_vid)
                self.catalog.mark_vector_cleanup_job_done(jid)
                cleaned += 1

                try:
                    self.catalog._conn.execute(
                        """
                        UPDATE archive_run_files
                        SET stage = 'done',
                            vector_status = ?,
                            wait_reason = NULL,
                            error_message = ?,
                            updated_at = ?
                        WHERE doc_id = ?
                          AND (version_id = ? OR version_id IS NULL)
                          AND (stage = 'activation_pending' OR vector_status = 'activation_pending')
                        """,
                        (desired_status, ver_err, datetime.now(timezone.utc).isoformat(), jd_id, eff_vid),
                    )
                    self.catalog._conn.commit()
                except Exception:
                    pass
            except Exception as exc:
                failed += 1
                err_txt = str(exc)
                errors.append(err_txt)
                if needs_activate and not sqlite_published and hasattr(self.catalog, "mark_document_vector_activation_pending"):
                    try:
                        self.catalog.mark_document_vector_activation_pending(jd_id, eff_vid, error=err_txt)
                    except Exception:
                        pass
                try:
                    self.catalog.mark_vector_cleanup_job_error(jid, err_txt, retry_delay_sec=0.5)
                except Exception:
                    pass

        if (activated > 0 or cleaned > 0) and hasattr(self.catalog, "get_vector_verification_summary"):
            try:
                v_sum = self.catalog.get_vector_verification_summary(
                    expected_model=getattr(self.ollama, "embedding_model", None),
                    expected_digest=getattr(self.ollama, "expected_model_digest", None),
                    qdrant_enabled=bool(self.vector_store and self.vector_store.enabled),
                    qdrant_points=self.vector_store.total_points() if (self.vector_store and self.vector_store.enabled) else 0,
                    qdrant_model=self.vector_store.collection_embedding_model() if (self.vector_store and self.vector_store.enabled) else None,
                    qdrant_dim=self.vector_store.collection_dim() if (self.vector_store and self.vector_store.enabled) else None,
                    qdrant_digest=self.vector_store.collection_model_digest() if (self.vector_store and self.vector_store.enabled) else None,
                )
                if int((v_sum.get("counts") or {}).get("activation_pending") or 0) == 0:
                    now_iso = datetime.now(timezone.utc).isoformat()
                    pending_runs = self.catalog._conn.execute(
                        "SELECT run_id, failed_files FROM archive_runs WHERE current_stage = 'activation_pending'"
                    ).fetchall()
                    for pr in pending_runs:
                        next_stat = "completed_with_errors" if int(pr["failed_files"] or 0) > 0 else "completed"
                        self.catalog.update_archive_run(
                            str(pr["run_id"]),
                            status=next_stat,
                            current_stage="done",
                            qdrant_verified=bool(v_sum.get("vectors_ready")),
                            eta_note="Tamamlandı",
                            error_message=None if next_stat == "completed" else "Bazı dosyalarda hata oluştu.",
                            finished_at=now_iso,
                        )
            except Exception:
                pass

        remaining = len(self.catalog.list_pending_vector_cleanup_jobs(doc_id=doc_id, limit=limit))
        if hasattr(self.catalog, "list_pending_staged_vector_cleanups"):
            remaining += len(self.catalog.list_pending_staged_vector_cleanups(doc_id=doc_id, limit=limit))
        return {
            "cleaned": cleaned,
            "staged_vectors_cleaned": int(staged_res.get("cleaned") or 0),
            "activated": activated,
            "failed": failed,
            "pending": remaining,
            "errors": errors,
        }

    def _publish_and_cleanup_vector_version(
        self,
        doc_id: int,
        version_id: int,
        vec_info: dict[str, Any],
    ) -> dict[str, Any]:
        """Qdrant'ta yeni sürümü aktif edip SQLite yayını kalıcılaştıktan sonra eski noktaları temizler."""
        out = dict(vec_info or {})
        if not self.vector_store or not self.vector_store.enabled:
            return out
        raw_status = str(out.get("vector_status") or "")
        if raw_status not in {"activation_pending", "synced", "hash_fallback", "not_applicable"}:
            return out
        desired_status = str(
            out.get("desired_vector_status")
            or ("not_applicable" if raw_status == "not_applicable" else ("hash_fallback" if raw_status == "hash_fallback" else "synced"))
        )
        desired_err = out.get("error") if desired_status == "hash_fallback" else None
        exp_pts = int(out.get("expected_points") or 0)

        def _pending_result(err_txt: str) -> dict[str, Any]:
            if hasattr(self.catalog, "mark_document_vector_activation_pending"):
                try:
                    self.catalog.mark_document_vector_activation_pending(doc_id, version_id, error=err_txt)
                except Exception:
                    pass
            if hasattr(self.catalog, "list_pending_vector_cleanup_jobs"):
                try:
                    jobs = self.catalog.list_pending_vector_cleanup_jobs(doc_id=doc_id, limit=10)
                    matched = next((j for j in jobs if int(j["keep_version_id"]) == int(version_id)), None)
                    if matched is None and hasattr(self.catalog, "enqueue_vector_cleanup_job"):
                        jid = self.catalog.enqueue_vector_cleanup_job(
                            doc_id,
                            version_id,
                            phase="activate",
                            desired_vector_status=desired_status,
                        )
                    else:
                        jid = int(matched["id"]) if matched else 0
                    if jid and hasattr(self.catalog, "mark_vector_cleanup_job_error"):
                        self.catalog.mark_vector_cleanup_job_error(jid, err_txt, retry_delay_sec=0.5)
                except Exception:
                    pass
            out["vector_status"] = "activation_pending"
            out["desired_vector_status"] = desired_status
            out["activation_pending"] = True
            out["cleanup_pending"] = True
            out["activation_error"] = err_txt
            out["cleanup_error"] = err_txt
            out["error"] = err_txt
            return out

        if hasattr(self.vector_store, "activate_doc_version"):
            try:
                self._call_activate_doc_version(doc_id, version_id, expected_count=exp_pts)
            except Exception as exc:
                return _pending_result(str(exc))

        try:
            if hasattr(self.catalog, "mark_document_vector_activated"):
                self.catalog.mark_document_vector_activated(
                    doc_id,
                    version_id,
                    vector_status=desired_status,
                    vector_error=desired_err,
                )
        except Exception as exc:
            return _pending_result(str(exc))

        if hasattr(self.catalog, "mark_vector_cleanup_job_activated"):
            try:
                self.catalog.mark_vector_cleanup_job_activated(doc_id, version_id)
            except Exception:
                pass
        out["vector_status"] = desired_status
        out["desired_vector_status"] = desired_status
        out["activation_pending"] = False
        out["activation_error"] = None
        out["error"] = desired_err

        cleanup_res = self.run_pending_vector_cleanups(doc_id=doc_id, limit=20)
        out["cleanup_pending"] = bool(cleanup_res.get("pending", 0) > 0)
        if cleanup_res.get("errors"):
            out["cleanup_error"] = cleanup_res["errors"][0]
        return out

    def _sync_doc_to_vector_store(
        self,
        doc_id: int,
        version_id: int,
        confidentiality: str,
        embedding_model_label: str,
        *,
        require_vector_sync: bool = False,
        live_digest: Optional[str] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        vec_info = self._stage_doc_to_vector_store(
            doc_id,
            version_id,
            confidentiality,
            embedding_model_label,
            require_vector_sync=require_vector_sync,
            live_digest=live_digest,
            progress_callback=progress_callback,
            stage_as_inactive=True,
            cancel_check=cancel_check,
        )
        return self._publish_and_cleanup_vector_version(doc_id, version_id, vec_info)

    def _enqueue_deep_analysis_if_needed(self, doc_id: int, version_id: int) -> int:
        if not hasattr(self.catalog, "enqueue_processing_job"):
            return 0
        index_version_id = (
            self.catalog.get_current_index_version_id()
            if hasattr(self.catalog, "get_current_index_version_id")
            else self.catalog.ensure_default_index_version()
        )
        enqueued = 0
        self.catalog.enqueue_processing_job(
            ProcessingJobRecord(
                doc_id=doc_id,
                version_id=version_id,
                index_version_id=index_version_id,
                section_db_id=None,
                job_type=JobType.DOCUMENT_PROFILE,
                status=JobStatus.PENDING,
            )
        )
        enqueued += 1
        sec_rows = self.catalog._conn.execute(
            "SELECT id FROM sections WHERE doc_id = ? AND version_id = ?",
            (doc_id, version_id),
        ).fetchall()
        for sr in sec_rows:
            self.catalog.enqueue_processing_job(
                ProcessingJobRecord(
                    doc_id=doc_id,
                    version_id=version_id,
                    index_version_id=index_version_id,
                    section_db_id=int(sr["id"]),
                    job_type=JobType.SECTION_PROFILE,
                    status=JobStatus.PENDING,
                )
            )
            enqueued += 1
        return enqueued

    def ingest_file(
        self,
        path,
        record=None,
        use_remote_embeddings: bool = True,
        *,
        stage_callback: Optional[Callable[[dict[str, Any]], None]] = None,
        source_id: Optional[str] = None,
        require_vector_sync: bool = False,
        enqueue_deep_jobs: Optional[bool] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        reextract: bool = False,
    ):
        path = Path(path).resolve()
        if not self.policy.is_path_allowed(path):
            raise PermissionError(f"İzin verilmeyen arşiv yolu: {path}")

        def _emit(stage: str, **extra: Any) -> None:
            if stage_callback is not None:
                try:
                    stage_callback({"file_path": str(path), "stage": stage, **extra})
                except Exception:
                    pass

        def _check_cancelled(msg: str = "Dosya işleme kullanıcı tarafından duraklatıldı.") -> None:
            if cancel_check is not None and cancel_check():
                raise OperationPausedError(msg)

        file_lock = _get_file_lock(self.catalog, path)
        with file_lock:
            _check_cancelled()
            _emit("inspecting")
            if self.vector_store is not None and getattr(self.vector_store, "is_warming_up", lambda: False)():
                self.vector_store.ensure_ready()
            record = record or self.filesystem.inspect_file(path, deep_check=False)
            old = self.catalog._conn.execute("SELECT * FROM documents WHERE file_path=?", (str(path),)).fetchone()
            resolved_source_id = source_id or (
                self.catalog.resolve_source_id_for_path(str(path))
                if hasattr(self.catalog, "resolve_source_id_for_path")
                else None
            )
            signature = PIPELINE_VERSION + (":structured" if self.structural else ":legacy")
            signature += f":{self.structure.pdf_backend}:{self.structure.max_chunk_chars}:{self.structure.chunk_overlap_chars}:profiles={self.build_profiles}"
            cached_extraction = None
            if not reextract and old and record.sha256 and old['sha256'] == record.sha256:
                version = self.catalog.get_active_document_version(old['id'])
                extracted = self.catalog.get_extraction(version['id']) if version else None
                if (extracted and extracted['pipeline_version'] == signature
                        and not json.loads(extracted['extraction_json']).get('extraction_strategy', '').startswith('docling_failed')):
                    record.health_status = FileHealthStatus(old['health_status'])
                    record.status_detail = old['status_detail'] or ''
                    record.page_or_sheet_count = old['page_or_sheet_count']
                    record.confidentiality = ConfidentialityLevel(old['confidentiality'])
                    stored_mdl_row = self.catalog._conn.execute(
                        "SELECT embedding_model FROM chunks WHERE doc_id = ? AND version_id = ? AND embedding_model IS NOT NULL LIMIT 1",
                        (old['id'], version['id']),
                    ).fetchone()
                    stored_mdl = stored_mdl_row["embedding_model"] if stored_mdl_row else "stored"
                    # Yalnız vektör henüz doğrulanmamışsa veya hatalı/eksikse Qdrant senkronizasyonu yap
                    old_map: dict[str, Any] = {str(k): old[k] for k in old.keys()}
                    old_vec_status = str(old_map.get("vector_status") or "unmeasured")
                    expected_mdl = getattr(self.vector_store, "expected_embedding_model", None) or getattr(self.ollama, "embedding_model", None)
                    model_same = True
                    if expected_mdl and stored_mdl and stored_mdl != "stored":
                        model_same = OllamaModel.embedding_models_match(expected_mdl, stored_mdl)
                    if old_vec_status == "synced" and model_same and self.vector_store and self.vector_store.enabled:
                        pts_exp = int(old_map.get("vector_points_expected") or 0)
                        pts_wr = int(old_map.get("vector_points_written") or 0)
                        vec_info = {
                            "vector_status": "synced",
                            "vector_model": old_map.get("vector_model") or stored_mdl,
                            "vector_dim": old_map.get("vector_dim"),
                            "vector_digest": old_map.get("vector_digest"),
                            "expected_points": pts_exp,
                            "written_points": pts_wr,
                            "error": None,
                        }
                        self.run_pending_vector_cleanups(doc_id=int(old['id']), limit=10)
                    elif old_vec_status == "activation_pending" and model_same and self.vector_store and self.vector_store.enabled:
                        _emit("qdrant_sync")
                        pts_exp = int(old_map.get("vector_points_expected") or 0)
                        pts_wr = int(old_map.get("vector_points_written") or 0)
                        staged_count = 0
                        if hasattr(self.vector_store, "count_doc_version_points"):
                            try:
                                staged_count = int(
                                    self.vector_store.count_doc_version_points(int(old["id"]), int(version["id"]))
                                )
                            except Exception:
                                staged_count = 0
                        if pts_exp > 0 and staged_count >= pts_exp:
                            vec_info = self._publish_and_cleanup_vector_version(
                                int(old["id"]),
                                int(version["id"]),
                                {
                                    "vector_status": "activation_pending",
                                    "desired_vector_status": "synced",
                                    "vector_model": old_map.get("vector_model") or stored_mdl,
                                    "vector_dim": old_map.get("vector_dim"),
                                    "vector_digest": old_map.get("vector_digest"),
                                    "expected_points": pts_exp,
                                    "written_points": max(pts_wr, staged_count),
                                    "error": None,
                                },
                            )
                        else:
                            _check_cancelled()
                            vec_info = self._sync_doc_to_vector_store(
                                old['id'],
                                version['id'],
                                record.confidentiality.value,
                                stored_mdl,
                                require_vector_sync=require_vector_sync,
                                progress_callback=lambda w, t: _emit("qdrant_sync", chunks_written=w, chunks_expected=t),
                                cancel_check=cancel_check,
                            )
                    else:
                        _check_cancelled()
                        _emit("qdrant_sync")
                        vec_info = self._sync_doc_to_vector_store(
                            old['id'],
                            version['id'],
                            record.confidentiality.value,
                            stored_mdl,
                            require_vector_sync=require_vector_sync,
                            progress_callback=lambda w, t: _emit("qdrant_sync", chunks_written=w, chunks_expected=t),
                            cancel_check=cancel_check,
                        )
                    _emit("done", vector_info=vec_info, changed=False)
                    return {'doc_id': old['id'], 'version_id': version['id'], 'changed': False, 'record': record, 'vector': vec_info}
                if extracted and extracted['pipeline_version'] == signature.replace('phase012-source-v4','phase012-source-v3',1):
                    from services.extraction_codec import decode_extraction
                    candidate = decode_extraction(json.loads(extracted['extraction_json']))
                    if not candidate.extraction_strategy.startswith('docling_failed'):
                        cached_extraction = candidate

            _check_cancelled()
            if old and record.health_status == FileHealthStatus.ACCESS_DENIED:
                raise OSError(record.status_detail or "Kaynağa erişilemiyor")
            terminal = {FileHealthStatus.ACCESS_DENIED, FileHealthStatus.EMPTY, FileHealthStatus.UNSUPPORTED}
            if (
                not reextract
                and old
                and not old['is_deleted']
                and record.health_status in terminal
                and record.health_status != FileHealthStatus.ACCESS_DENIED
                and old['health_status'] == record.health_status.value
                and old['size_bytes'] == record.size_bytes
                and (old['modified_at'] or '') == (record.modified_at or '')
            ):
                _emit("done", changed=False)
                return {'doc_id': old['id'], 'changed': False, 'record': record, 'vector': {'vector_status': 'not_applicable', 'expected_points': 0, 'written_points': 0}}
            if record.health_status in terminal:
                extraction = ExtractionResult(str(path), record.health_status, record.status_detail)
            else:
                _check_cancelled()
                _emit("extract")
                extraction = cached_extraction or (self.structure.extract_structured(path) if self.structural
                              else self.filesystem.extractor.extract(path))
                _check_cancelled()
                # A source changing during extraction must never commit under the old hash.
                if self.filesystem.compute_sha256(path) != record.sha256:
                    raise OSError(f"Dosya işleme sırasında değişti; yeniden denenmeli: {path.name}")
            if old and extraction.health_status in {FileHealthStatus.ACCESS_DENIED, FileHealthStatus.CORRUPTED, FileHealthStatus.ENCRYPTED}:
                raise OSError(extraction.status_detail or "Kaynak okunamadı")
            if reextract and not (extraction.chunks or extraction.cells):
                raise OSError(extraction.status_detail or "Yeniden işleme sonucunda okunabilir içerik bulunamadı.")
            record.health_status = extraction.health_status
            record.status_detail = extraction.status_detail
            record.page_or_sheet_count = extraction.page_or_sheet_count
            record.confidentiality = self.policy.classify_confidentiality(path, extraction.full_text)
            if self.structural and extraction.sections:
                from services.source_validation import validate_extraction
                from services.extraction_codec import link_heading_only_sections
                link_heading_only_sections(extraction)
                validate_extraction(extraction)
            _check_cancelled()
            _emit("embed", chunks_expected=len(extraction.chunks), chunks_written=0)
            is_eg2 = bool(
                hasattr(self.ollama, "is_embeddinggemma2_model")
                and self.ollama.is_embeddinggemma2_model(getattr(self.ollama, "embedding_model", ""))
            )
            embed_kwargs: dict[str, Any] = {"use_remote_if_available": use_remote_embeddings}
            if is_eg2:
                doc_titles = [
                    f"{record.name} - {c.section_title}".strip(" -") if c.section_title else record.name
                    for c in extraction.chunks
                ]
                embed_kwargs["input_role"] = "document"
                embed_kwargs["titles"] = doc_titles
            if cancel_check is not None and self._accepts_kwarg(self.ollama.embed_texts, "cancel_check"):
                embed_kwargs["cancel_check"] = cancel_check
            vectors, emb_model_used = self.ollama.embed_texts(
                [c.text for c in extraction.chunks],
                **embed_kwargs,
            )
            _check_cancelled()
            if extraction.chunks and record.health_status not in terminal:
                if self.filesystem.compute_sha256(path) != record.sha256:
                    raise OSError(f"Dosya vektörleme sırasında değişti; eski içerik yazılmadı: {path.name}")

            live_digest = None
            if not str(emb_model_used or "").startswith("deterministic-hash-"):
                live_digest = getattr(self.ollama, "last_embed_model_digest", None)
                if not live_digest and hasattr(self.ollama, "get_live_embedding_digest"):
                    live_digest = self.ollama.get_live_embedding_digest()
            recorded_cat_digest = (
                self.catalog.get_recorded_embedding_digest()
                if hasattr(self.catalog, "get_recorded_embedding_digest")
                else None
            )
            expected_opt_digest = (
                getattr(self.vector_store, "expected_model_digest", None)
                or getattr(self.ollama, "expected_model_digest", None)
            )
            if not str(emb_model_used or "").startswith("deterministic-hash-"):
                if expected_opt_digest and live_digest and str(expected_opt_digest).strip() != str(live_digest).strip():
                    raise RuntimeError(
                        f"Model ağırlık özeti (digest) profil beklentisiyle uyuşmuyor: "
                        f"beklenen_profil_digest='{expected_opt_digest}', canlı_model_digest='{live_digest}'. Yazma durduruldu."
                    )
                if recorded_cat_digest and live_digest and str(recorded_cat_digest).strip() != str(live_digest).strip():
                    raise RuntimeError(
                        f"Model ağırlık özeti (digest) SQLite katalog kaydıyla uyuşmuyor: "
                        f"katalog_digest='{recorded_cat_digest}', canlı_model_digest='{live_digest}'. Yazma durduruldu."
                    )
                if expected_opt_digest and recorded_cat_digest and str(expected_opt_digest).strip() != str(recorded_cat_digest).strip():
                    raise RuntimeError(
                        f"Model ağırlık özeti (digest) profil ve SQLite katalog arasında uyuşmuyor: "
                        f"beklenen_profil_digest='{expected_opt_digest}', katalog_digest='{recorded_cat_digest}'. Yazma durduruldu."
                    )
            if self.vector_store and self.vector_store.enabled and vectors:
                current_dim = self.vector_store.collection_dim()
                if current_dim and self.vector_store.total_points() > 0 and any(len(v) != current_dim for v in vectors):
                    raise RuntimeError("Embedding boyutu mevcut indeksle uyuşmuyor; katalog sürümü korunuyor. Modeli kontrol edin.")
                self.vector_store.validate_model_compatibility(
                    incoming_model=emb_model_used,
                    vector_dim=len(vectors[0]),
                    require_dense=is_eg2,
                    allow_recreate=False,
                    incoming_digest=live_digest,
                    catalog_digest=recorded_cat_digest,
                )
            elif (require_vector_sync or (old is not None and self.vector_store is not None and getattr(self.vector_store, "error_detail", None))) and vectors:
                raise RuntimeError(
                    getattr(self.vector_store, "error_detail", None)
                    or "Qdrant vektör deposu erişilemiyor; mevcut sağlıklı sürüm korunuyor."
                )

            _check_cancelled()
            _emit("sqlite_commit", chunks_expected=len(extraction.chunks), chunks_written=0)
            precomputed_profiles: Optional[dict[str, Any]] = None
            if self.build_profiles and extraction.sections and hasattr(self.profiles, "prepare_hierarchy_payload"):
                prep_kwargs: dict[str, Any] = {"use_remote_embeddings": use_remote_embeddings}
                if cancel_check is not None and self._accepts_kwarg(self.profiles.prepare_hierarchy_payload, "cancel_check"):
                    prep_kwargs["cancel_check"] = cancel_check
                precomputed_profiles = self.profiles.prepare_hierarchy_payload(
                    record.name,
                    record.category.value,
                    extraction.sections,
                    **prep_kwargs,
                )
            _check_cancelled()
            auto_deep = (
                bool(enqueue_deep_jobs)
                if enqueue_deep_jobs is not None
                else os.getenv("ISTANBULZEMIN_AUTO_DEEP_ANALYSIS", "0").strip() in {"1", "true", "True", "yes"}
            )
            deep_enqueued = 0
            staged_doc_id: Optional[int] = None
            staged_ver_id: Optional[int] = None
            is_indexable = False
            staged_collection: Optional[str] = None
            if self.vector_store is not None:
                if vectors and hasattr(self.vector_store, "target_collection_for_dim"):
                    staged_collection = self.vector_store.target_collection_for_dim(len(vectors[0]))
                else:
                    staged_collection = getattr(self.vector_store, "collection_name", None)
            try:
                _check_cancelled()
                with self.catalog.atomic(label="ingest_stage_catalog"):
                    stage_info = self.catalog.stage_document_version(
                        record,
                        extraction.chunks,
                        extraction.cells,
                        vectors,
                        extraction.sections,
                        force_reindex=True,
                        embedding_model=emb_model_used,
                        source_id=resolved_source_id,
                        target_collection=staged_collection,
                    )
                    doc_id = int(stage_info["doc_id"])
                    staged_doc_id = doc_id
                    committed_ver_id = int(stage_info["version_id"])
                    staged_ver_id = committed_ver_id
                    is_indexable = bool(stage_info["is_indexable"])
                    self.catalog._conn.execute(
                        'INSERT INTO source_extractions VALUES(?,?,?,?,?)',
                        (committed_ver_id, signature, extraction.full_text,
                         json.dumps(asdict(extraction), ensure_ascii=False), datetime.now(timezone.utc).isoformat()),
                    )
                    if self.build_profiles and extraction.sections:
                        bsh_kwargs: dict[str, Any] = {
                            "use_remote_embeddings": use_remote_embeddings,
                            "version_id": committed_ver_id,
                        }
                        if precomputed_profiles is not None and self._accepts_kwarg(
                            self.profiles.build_and_save_hierarchy, "precomputed"
                        ):
                            bsh_kwargs["precomputed"] = precomputed_profiles
                        self.profiles.build_and_save_hierarchy(
                            doc_id,
                            extraction.sections,
                            extraction.chunks,
                            extraction.cells,
                            **bsh_kwargs,
                        )
                    # A model outage halfway through card creation must not commit a
                    # mixed-dimension version. Roll back the whole SQLite transaction.
                    if self.vector_store and self.vector_store.enabled and vectors:
                        import math
                        expected_dim = len(vectors[0])
                        for table in ("chunks", "section_profiles", "document_profiles"):
                            for row in self.catalog._conn.execute(
                                f"SELECT embedding_json, embedding_model FROM {table} WHERE doc_id=? AND version_id=?",
                                (doc_id, committed_ver_id),
                            ).fetchall():
                                if row[0]:
                                    vec = json.loads(row[0])
                                    if len(vec) != expected_dim or not all(math.isfinite(float(v)) for v in vec):
                                        raise RuntimeError("Belge vektörleri tutarsız; önceki katalog sürümü korundu.")
                                if row[1] and emb_model_used and not OllamaModel.embedding_models_match(row[1], emb_model_used):
                                    raise RuntimeError("Belge vektörleri farklı modellerle karıştı; önceki katalog sürümü korundu.")

                    if auto_deep and (extraction.chunks or extraction.sections):
                        _emit("deep_enqueue")
                        deep_enqueued = self._enqueue_deep_analysis_if_needed(doc_id, committed_ver_id)

                _check_cancelled()
                _emit("qdrant_sync", chunks_expected=len(extraction.chunks), chunks_written=0)
                vec_info = self._stage_doc_to_vector_store(
                    doc_id,
                    committed_ver_id,
                    record.confidentiality.value,
                    emb_model_used,
                    require_vector_sync=require_vector_sync,
                    live_digest=live_digest,
                    progress_callback=lambda w, t: _emit("qdrant_sync", chunks_written=w, chunks_expected=t),
                    stage_as_inactive=True,
                    defer_catalog_writes=True,
                    cancel_check=cancel_check,
                )

                with self.catalog.atomic(label="ingest_commit_version"):
                    self.catalog.commit_staged_document_version(
                        doc_id,
                        committed_ver_id,
                        record,
                        extraction.chunks,
                        is_indexable,
                        has_sections=bool(extraction.sections),
                        source_id=resolved_source_id,
                        vec_info=vec_info,
                    )
            except Exception:
                # Yalnızca hazırlanan yeni staged sürümü (Qdrant + SQLite) temizle; önceki etkin sürüme dokunma.
                qdrant_deleted = False
                if staged_doc_id is not None and staged_ver_id is not None and self.vector_store and self.vector_store.enabled:
                    if hasattr(self.vector_store, "delete_doc_version"):
                        try:
                            del_sig = inspect.signature(self.vector_store.delete_doc_version)
                            if "collection_name" in del_sig.parameters:
                                del_ok = self.vector_store.delete_doc_version(
                                    staged_doc_id,
                                    staged_ver_id,
                                    collection_name=staged_collection,
                                )
                            else:
                                del_ok = self.vector_store.delete_doc_version(staged_doc_id, staged_ver_id)
                            qdrant_deleted = del_ok is not False
                        except Exception:
                            qdrant_deleted = False
                if staged_doc_id is not None and staged_ver_id is not None and hasattr(self.catalog, "cleanup_staged_document_version"):
                    try:
                        cs_sig = inspect.signature(self.catalog.cleanup_staged_document_version)
                        if "enqueue_vector_cleanup" in cs_sig.parameters:
                            self.catalog.cleanup_staged_document_version(
                                staged_doc_id,
                                staged_ver_id,
                                enqueue_vector_cleanup=(not qdrant_deleted),
                                reason="ingest_exception",
                            )
                        else:
                            self.catalog.cleanup_staged_document_version(staged_doc_id, staged_ver_id)
                    except Exception:
                        pass
                raise

            # SQLite işlemi kalıcı olarak commit edildi; şimdi yeni sürümü Qdrant'ta aktif et ve eski noktaları iş ile temizle.
            vec_info = self._publish_and_cleanup_vector_version(doc_id, committed_ver_id, vec_info)
            _emit("done", vector_info=vec_info, changed=True, deep_enqueued=deep_enqueued)
            return {
                'doc_id': doc_id,
                'version_id': committed_ver_id,
                'changed': True,
                'record': record,
                'vector': vec_info,
                'deep_enqueued': deep_enqueued,
            }

    def record_failure(self, path, detail):
        self.catalog._conn.execute(
            'INSERT INTO ingestion_events(file_path,status,detail,recorded_at) VALUES(?,?,?,?)',
            (str(path), 'failed', str(detail), datetime.now(timezone.utc).isoformat()))
        self.catalog._conn.commit()

    def scan(self, roots, progress_callback=None, use_remote_embeddings: bool = True):
        discovered = self.filesystem.scan_archive(roots, deep_check=False)
        report = ArchiveInventoryReport(
            discovered.root_paths,
            discovered.scanned_at,
            walk_errors=list(getattr(discovered, "walk_errors", []) or []),
        )
        for we in report.walk_errors:
            try:
                self.record_failure(we.get("path", ""), f"[{we.get('stage', 'walk')}] {we.get('error', '')}")
            except Exception:
                pass
        total = len(discovered.records)
        for idx, record in enumerate(discovered.records, start=1):
            try:
                if use_remote_embeddings:
                    result = self.ingest_file(record.path, record)
                else:
                    result = self.ingest_file(record.path, record, use_remote_embeddings=False)
                res_record = result.get('record')
                if isinstance(res_record, FileInventoryRecord):
                    record = res_record
            except PermissionError:
                raise
            except Exception as exc:
                record.health_status = FileHealthStatus.ACCESS_DENIED if isinstance(exc, OSError) else FileHealthStatus.CORRUPTED
                record.status_detail = f"İşlem tamamlanmadı; katalog ve vektör durumu yeniden kontrol edilmeli: {exc}"
                self.record_failure(record.path, record.status_detail)
            self.filesystem._accumulate_record(report, record)
            if progress_callback is not None:
                progress_callback(idx, total, record)
        return report
