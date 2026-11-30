"""İstanbulzemin AI — 3 GB Pilot ve Katalog Salt-Okunur Denetim Servisi (B09).

Özellikler:
- Çalışan veya canlı SQLite veritabanına ve Qdrant deposuna ASLA yazma/şema değişikliği yapmaz (`?mode=ro` URI).
- Pilot kök dizinlerini, `documents`/`document_versions`/`source_extractions` kapsamını,
  `index_versions` (model, embedding boyutu, prompt/sürüm), `processing_jobs` (bekleyen, çalışan,
  başarısız, eski/doğrulanmamış), kart durumlarını (`model_generated`, `draft`, `legacy_unverified`)
  ve SQLite ↔ Qdrant nokta eşleşmesini (UUID düzeyinde) denetler.
"""

from __future__ import annotations

import base64
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Optional, Sequence

from services.vector_store_service import VectorStoreService

_UUID_BYTES_RE = re.compile(rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def _decode_qdrant_row_id(raw_id: Any) -> str:
    s = str(raw_id or "").strip()
    if len(s) == 36 and s.count("-") == 4:
        return s.lower()
    try:
        decoded = base64.b64decode(s.encode("ascii"), validate=False)
        m = _UUID_BYTES_RE.search(decoded)
        if m:
            return m.group(0).decode("ascii").lower()
    except Exception:
        pass
    return s


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    resolved = db_path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"SQLite veritabanı bulunamadı: {resolved}")
    uri = f"file:{resolved.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _inspect_roots_readonly(roots: Sequence[Path]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for root in roots:
        p = Path(root)
        if not p.exists():
            summaries.append({"path": str(p), "exists": False, "total_files": 0, "total_bytes": 0})
            continue
        ext_counts: Counter[str] = Counter()
        total_bytes = 0
        total_files = 0
        errors: list[str] = []
        for dirpath, _, filenames in os.walk(p, onerror=lambda e: errors.append(str(e))):
            for fname in filenames:
                fp = Path(dirpath) / fname
                try:
                    sz = fp.stat().st_size
                except OSError as exc:
                    errors.append(str(exc))
                    continue
                total_files += 1
                total_bytes += sz
                ext_counts[fp.suffix.lower() or "(yok)"] += 1
        summaries.append(
            {
                "path": str(p),
                "exists": True,
                "total_files": total_files,
                "total_bytes": total_bytes,
                "total_gb": round(total_bytes / (1024**3), 4),
                "top_extensions": dict(ext_counts.most_common(12)),
                "access_errors": errors[:10],
            }
        )
    return summaries


def _inspect_qdrant_readonly(qdrant_dir: Optional[Path]) -> dict[str, Any]:
    if qdrant_dir is None:
        return {"exists": False, "collections": []}
    qpath = Path(qdrant_dir)
    if not qpath.exists():
        return {"exists": False, "path": str(qpath), "collections": []}

    meta_info: dict[str, Any] = {}
    meta_file = qpath / "meta.json"
    if meta_file.exists():
        try:
            meta_info = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta_info = {}

    collections_out: list[dict[str, Any]] = []
    col_root = qpath / "collection"
    if col_root.exists():
        for cdir in sorted(p for p in col_root.iterdir() if p.is_dir()):
            storage_db = cdir / "storage.sqlite"
            col_meta = (meta_info.get("collections") or {}).get(cdir.name) or {}
            vec_cfg = col_meta.get("vectors") or {}
            vec_size = vec_cfg.get("size") if isinstance(vec_cfg, dict) else None
            points_count = 0
            if storage_db.exists():
                qconn = _open_readonly_sqlite(storage_db)
                try:
                    points_count = int(qconn.execute("SELECT COUNT(*) FROM points").fetchone()[0])
                finally:
                    qconn.close()
            collections_out.append(
                {
                    "name": cdir.name,
                    "storage_sqlite": str(storage_db),
                    "storage_size_mb": round(storage_db.stat().st_size / (1024**2), 2) if storage_db.exists() else 0.0,
                    "vector_dim": vec_size,
                    "points_count": points_count,
                }
            )

    return {
        "exists": True,
        "path": str(qpath),
        "collections": collections_out,
    }


def _check_qdrant_id_parity(
    conn: sqlite3.Connection,
    qdrant_dir: Path,
    collection_name: str,
) -> dict[str, Any]:
    storage_db = qdrant_dir / "collection" / collection_name / "storage.sqlite"
    if not storage_db.exists():
        return {"checked": False, "reason": "storage.sqlite bulunamadı"}

    expected_pairs: dict[int, list[tuple[int, Optional[int]]]] = {1: [], 2: [], 3: []}
    for r in conn.execute(
        """
        SELECT dp.id, dp.version_id FROM document_profiles dp
        JOIN document_versions v ON v.id = dp.version_id
        JOIN documents d ON d.id = dp.doc_id
        WHERE v.is_active = 1 AND d.is_deleted = 0
        """
    ):
        expected_pairs[1].append((int(r[0]), int(r[1]) if r[1] is not None else None))

    for r in conn.execute(
        """
        SELECT sp.id, sp.version_id FROM section_profiles sp
        JOIN document_versions v ON v.id = sp.version_id
        JOIN documents d ON d.id = sp.doc_id
        WHERE v.is_active = 1 AND d.is_deleted = 0
        """
    ):
        expected_pairs[2].append((int(r[0]), int(r[1]) if r[1] is not None else None))

    for r in conn.execute(
        """
        SELECT c.id, c.version_id FROM chunks c
        JOIN document_versions v ON v.id = c.version_id
        JOIN documents d ON d.id = c.doc_id
        WHERE v.is_active = 1 AND d.is_deleted = 0
        """
    ):
        expected_pairs[3].append((int(r[0]), int(r[1]) if r[1] is not None else None))

    qconn = _open_readonly_sqlite(storage_db)
    try:
        actual_ids = {_decode_qdrant_row_id(r[0]) for r in qconn.execute("SELECT id FROM points")}
    finally:
        qconn.close()

    accepted_ids: set[str] = set()
    missing_count = 0
    for lvl, pairs in expected_pairs.items():
        for rid, vid in pairs:
            ver_id_str = VectorStoreService.point_id(lvl, rid, version_id=vid).lower() if vid is not None else None
            leg_id_str = VectorStoreService.point_id(lvl, rid).lower()
            if ver_id_str and ver_id_str in actual_ids:
                accepted_ids.add(ver_id_str)
            elif leg_id_str in actual_ids:
                accepted_ids.add(leg_id_str)
            else:
                missing_count += 1

    orphan_in_qdrant = actual_ids - accepted_ids
    expected_total = sum(len(pairs) for pairs in expected_pairs.values())
    return {
        "checked": True,
        "collection_name": collection_name,
        "expected_by_level": {
            "L1_document_profiles": len(expected_pairs[1]),
            "L2_section_profiles": len(expected_pairs[2]),
            "L3_chunks": len(expected_pairs[3]),
        },
        "expected_total": expected_total,
        "qdrant_total": len(actual_ids),
        "missing_in_qdrant_count": missing_count,
        "orphan_in_qdrant_count": len(orphan_in_qdrant),
        "parity_ok": missing_count == 0 and len(orphan_in_qdrant) == 0,
    }


def benchmark_fts_queries_readonly(
    sqlite_path: Path | str,
    queries: Sequence[str],
    top_k: int = 10,
) -> dict[str, Any]:
    """Salt-okunur bağlantıyla SQLite FTS5 arama gecikmesini (P50/P95) ölçer."""
    db_path = Path(sqlite_path)
    conn = _open_readonly_sqlite(db_path)
    latencies: list[float] = []
    per_query: list[dict[str, Any]] = []
    try:
        has_fts = bool(
            conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks_fts'").fetchone()
        )
        if not has_fts:
            return {"fts_available": False, "queries": []}
        for q in queries:
            tokens = [tok.strip('"*') for tok in str(q).split() if len(tok.strip()) >= 2]
            if not tokens:
                continue
            fts_expr = " OR ".join(f'"{t}"' for t in tokens[:6])
            t0 = time.perf_counter()
            rows = conn.execute(
                """
                SELECT c.doc_id, c.id AS chunk_id, d.file_name, bm25(chunks_fts) AS rank
                FROM chunks_fts
                JOIN chunks c ON c.id = chunks_fts.rowid
                JOIN documents d ON d.id = c.doc_id
                WHERE chunks_fts MATCH ? AND d.is_deleted = 0
                ORDER BY rank ASC
                LIMIT ?
                """,
                (fts_expr, int(top_k)),
            ).fetchall()
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            latencies.append(dt_ms)
            per_query.append(
                {
                    "query": q,
                    "hits": len(rows),
                    "latency_ms": dt_ms,
                    "top_file": rows[0]["file_name"] if rows else None,
                }
            )
    finally:
        conn.close()

    sorted_lat = sorted(latencies)
    p50 = sorted_lat[len(sorted_lat) // 2] if sorted_lat else None
    p95 = sorted_lat[min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))] if sorted_lat else None
    return {
        "fts_available": True,
        "query_count": len(per_query),
        "p50_latency_ms": p50,
        "p95_latency_ms": p95,
        "queries": per_query,
    }


def audit_pilot_catalog(
    sqlite_path: Path | str,
    qdrant_dir: Optional[Path | str] = None,
    archive_roots: Optional[Sequence[Path | str]] = None,
    ollama: Optional[Any] = None,
    check_qdrant_parity: bool = True,
) -> dict[str, Any]:
    """Pilot veya ana katalog üzerinde salt-okunur kapsam, iş kuyruğu ve Qdrant eşleşme denetimi yapar."""
    db_path = Path(sqlite_path)
    resolved_qdrant = Path(qdrant_dir) if qdrant_dir is not None else db_path.resolve().with_suffix(".qdrant")
    conn = _open_readonly_sqlite(db_path)
    try:
        table_names = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        doc_total = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        doc_deleted = int(conn.execute("SELECT COUNT(*) FROM documents WHERE is_deleted = 1").fetchone()[0])
        doc_active = doc_total - doc_deleted
        doc_indexed = int(
            conn.execute("SELECT COUNT(*) FROM documents WHERE is_deleted = 0 AND is_indexed = 1").fetchone()[0]
        )

        health_counts = {
            str(r[0]): int(r[1])
            for r in conn.execute(
                "SELECT COALESCE(health_status, 'unknown'), COUNT(*) FROM documents WHERE is_deleted = 0 GROUP BY health_status"
            ).fetchall()
        }
        category_counts = {
            str(r[0]): int(r[1])
            for r in conn.execute(
                "SELECT COALESCE(category, 'unknown'), COUNT(*) FROM documents WHERE is_deleted = 0 GROUP BY category"
            ).fetchall()
        }

        active_versions = int(
            conn.execute(
                "SELECT COUNT(*) FROM document_versions v JOIN documents d ON d.id = v.doc_id WHERE v.is_active = 1 AND d.is_deleted = 0"
            ).fetchone()[0]
        )
        source_extractions_count = (
            int(
                conn.execute(
                    """
                    SELECT COUNT(DISTINCT se.version_id)
                    FROM source_extractions se
                    JOIN document_versions v ON v.id = se.version_id
                    JOIN documents d ON d.id = v.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0
                    """
                ).fetchone()[0]
            )
            if "source_extractions" in table_names
            else 0
        )

        sections_count = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM sections s
                JOIN document_versions v ON v.id = s.version_id
                JOIN documents d ON d.id = s.doc_id
                WHERE v.is_active = 1 AND d.is_deleted = 0
                """
            ).fetchone()[0]
        )
        chunks_count = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM chunks c
                JOIN document_versions v ON v.id = c.version_id
                JOIN documents d ON d.id = c.doc_id
                WHERE v.is_active = 1 AND d.is_deleted = 0
                """
            ).fetchone()[0]
        )
        cells_count = int(conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]) if "cells" in table_names else 0
        facts_count = (
            int(conn.execute("SELECT COUNT(*) FROM extracted_facts").fetchone()[0])
            if "extracted_facts" in table_names
            else 0
        )

        # İş kuyruğu ayrımı (aktif/bekleyen, çalışan, başarısız, atlanan, eski doğrulanmamış)
        active_job_counts = {"pending": 0, "running": 0, "completed": 0, "failed": 0, "skipped": 0}
        if "processing_jobs" in table_names:
            for r in conn.execute(
                """
                SELECT j.status, COUNT(*)
                FROM processing_jobs j
                JOIN document_versions v ON v.id = j.version_id
                JOIN documents d ON d.id = j.doc_id
                WHERE v.is_active = 1 AND d.is_deleted = 0
                  AND (j.status != 'completed' OR j.attempt_count > 0)
                GROUP BY j.status
                """
            ).fetchall():
                active_job_counts[str(r[0])] = int(r[1])
            legacy_unverified_jobs = int(
                conn.execute(
                    "SELECT COUNT(*) FROM processing_jobs WHERE status = 'completed' AND attempt_count = 0"
                ).fetchone()[0]
            )
            failed_samples = [
                {
                    "job_id": r["id"],
                    "doc_id": r["doc_id"],
                    "job_type": r["job_type"],
                    "attempt_count": r["attempt_count"],
                    "error_message": r["error_message"],
                }
                for r in conn.execute(
                    """
                    SELECT j.id, j.doc_id, j.job_type, j.attempt_count, j.error_message
                    FROM processing_jobs j
                    WHERE j.status = 'failed'
                    ORDER BY j.id DESC
                    LIMIT 20
                    """
                ).fetchall()
            ]
        else:
            legacy_unverified_jobs = 0
            failed_samples = []

        # Kart durumları (model_generated / draft / legacy_unverified)
        doc_cards: dict[str, int] = {}
        sec_cards: dict[str, int] = {}
        if "document_profiles" in table_names:
            doc_cards = {
                str(r[0]): int(r[1])
                for r in conn.execute(
                    """
                    SELECT p.analysis_state, COUNT(*) FROM document_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0
                    GROUP BY p.analysis_state
                    """
                ).fetchall()
            }
        if "section_profiles" in table_names:
            sec_cards = {
                str(r[0]): int(r[1])
                for r in conn.execute(
                    """
                    SELECT p.analysis_state, COUNT(*) FROM section_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0
                    GROUP BY p.analysis_state
                    """
                ).fetchall()
            }

        combined_cards: dict[str, int] = {}
        for k, v in doc_cards.items():
            combined_cards[k] = combined_cards.get(k, 0) + v
        for k, v in sec_cards.items():
            combined_cards[k] = combined_cards.get(k, 0) + v

        analysis_runs_count = (
            int(conn.execute("SELECT COUNT(*) FROM analysis_runs").fetchone()[0])
            if "analysis_runs" in table_names
            else 0
        )
        index_versions = (
            [dict(r) for r in conn.execute("SELECT * FROM index_versions ORDER BY id DESC").fetchall()]
            if "index_versions" in table_names
            else []
        )

        task_runs_summary: dict[str, int] = {}
        if "task_runs" in table_names:
            task_runs_summary = {
                str(r[0]): int(r[1])
                for r in conn.execute("SELECT status, COUNT(*) FROM task_runs GROUP BY status").fetchall()
            }

        # Kaynak bütünlüğü ve sürüm bağlantısı kontrolleri
        orphan_chunks = int(
            conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE version_id NOT IN (SELECT id FROM document_versions)"
            ).fetchone()[0]
        )
        qdrant_info = _inspect_qdrant_readonly(resolved_qdrant)
        qdrant_parity: dict[str, Any] = {"checked": False, "reason": "Qdrant koleksiyonu bulunamadı."}
        if check_qdrant_parity and qdrant_info.get("collections"):
            chosen_col = max(qdrant_info["collections"], key=lambda c: int(c.get("points_count") or 0))
            qdrant_parity = _check_qdrant_id_parity(conn, resolved_qdrant, chosen_col["name"])

        model_gen_total = combined_cards.get("model_generated", 0)
        draft_total = combined_cards.get("draft", 0)
        legacy_card_total = combined_cards.get("legacy_unverified", 0)
        deep_analysis_complete = bool(
            active_job_counts.get("pending", 0) == 0
            and active_job_counts.get("running", 0) == 0
            and active_job_counts.get("failed", 0) == 0
            and draft_total == 0
            and legacy_card_total == 0
            and model_gen_total > 0
            and analysis_runs_count > 0
        )

        roots_audit = _inspect_roots_readonly([Path(r) for r in archive_roots]) if archive_roots else []
        ollama_status: Optional[dict[str, Any]] = None
        if ollama is not None:
            try:
                ollama_status = ollama.readiness()
            except Exception as exc:
                ollama_status = {"available": False, "error": str(exc)}

        return {
            "audited_at": _utc_now(),
            "read_only": True,
            "sqlite_path": str(db_path.resolve()),
            "sqlite_size_mb": round(db_path.stat().st_size / (1024**2), 2),
            "archive_roots": roots_audit,
            "documents": {
                "total": doc_total,
                "active": doc_active,
                "deleted": doc_deleted,
                "indexed": doc_indexed,
                "health_status": health_counts,
                "categories": category_counts,
            },
            "versions_and_extractions": {
                "active_versions": active_versions,
                "source_extractions_covered": source_extractions_count,
                "sections_active": sections_count,
                "chunks_active": chunks_count,
                "cells_total": cells_count,
                "extracted_facts_total": facts_count,
                "orphan_chunks_count": orphan_chunks,
            },
            "index_versions": index_versions,
            "processing_jobs": {
                "active_queue": active_job_counts,
                "legacy_unverified_count": legacy_unverified_jobs,
                "failed_samples": failed_samples,
            },
            "profile_cards": {
                "document_profiles": doc_cards,
                "section_profiles": sec_cards,
                "combined": combined_cards,
                "analysis_runs_count": analysis_runs_count,
                "deep_analysis_complete": deep_analysis_complete,
            },
            "task_runs": task_runs_summary,
            "qdrant": qdrant_info,
            "qdrant_parity": qdrant_parity,
            "ollama": ollama_status,
        }
    finally:
        conn.close()
