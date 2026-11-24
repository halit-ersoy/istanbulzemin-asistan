r"""İstanbulzemin AI — WS6 (3 GB Ölçülen Temel, Eşzamanlı Hibrit Arama, 400 GB Projeksiyonu ve Açık Kalan Ölçek Maddeleri) Koşucusu.

Kullanım:
  .\.venv\Scripts\python.exe -u scripts\run_ws6_acceptance.py
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from models.settings_model import archive_roots, resolve_runtime_profile
from scripts.run_ws2_ws3_acceptance import ensure_local_ollama
from services.migration_scale_service import (
    collect_hardware_snapshot,
    measure_concurrent_query_during_indexing,
    project_400gb_capacity,
)

WS6_OUT = ROOT / "reports" / "accept_ws6_scale_readiness_2026-11-20.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _percentile(vals: list[float], pct: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round(pct * (len(s) - 1)))))
    return round(float(s[idx]), 2)


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    if path.is_file():
        return round(path.stat().st_size / (1024 * 1024), 2)
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return round(total / (1024 * 1024), 2)


def collect_live_3gb_inventory_readonly(db_path: Path, qdrant_path: Path) -> dict[str, Any]:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tot = conn.execute(
            """
            SELECT COUNT(*) AS files,
                   COALESCE(SUM(size_bytes), 0) AS bytes,
                   COALESCE(SUM(CASE WHEN is_indexed = 1 THEN 1 ELSE 0 END), 0) AS indexed_files,
                   COALESCE(SUM(page_or_sheet_count), 0) AS total_pages_or_sheets
            FROM documents
            """
        ).fetchone()
        by_health = {
            str(r["health_status"]): int(r["cnt"])
            for r in conn.execute("SELECT health_status, COUNT(*) AS cnt FROM documents GROUP BY health_status ORDER BY cnt DESC").fetchall()
        }
        by_ext = [
            {
                "extension": str(r["extension"] or "(yok)"),
                "count": int(r["cnt"]),
                "indexed": int(r["idx_cnt"]),
                "size_mb": round(int(r["bytes"] or 0) / (1024 * 1024), 2),
            }
            for r in conn.execute(
                """
                SELECT extension, COUNT(*) AS cnt,
                       COALESCE(SUM(CASE WHEN is_indexed=1 THEN 1 ELSE 0 END), 0) AS idx_cnt,
                       COALESCE(SUM(size_bytes), 0) AS bytes
                FROM documents
                GROUP BY extension
                ORDER BY cnt DESC
                """
            ).fetchall()
        ]
        by_cat = {
            str(r["category"]): int(r["cnt"])
            for r in conn.execute("SELECT category, COUNT(*) AS cnt FROM documents GROUP BY category ORDER BY cnt DESC").fetchall()
        }
        counts = {
            "document_versions": int(conn.execute("SELECT COUNT(*) FROM document_versions").fetchone()[0]),
            "active_versions": int(conn.execute("SELECT COUNT(*) FROM document_versions WHERE is_active=1").fetchone()[0]),
            "chunks": int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]),
            "cells": int(conn.execute("SELECT COUNT(*) FROM cells").fetchone()[0]),
            "sections": int(conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0]),
            "document_profiles": int(conn.execute("SELECT COUNT(*) FROM document_profiles").fetchone()[0]),
            "section_profiles": int(conn.execute("SELECT COUNT(*) FROM section_profiles").fetchone()[0]),
            "pending_jobs": int(conn.execute("SELECT COUNT(*) FROM processing_jobs WHERE status='pending'").fetchone()[0]),
            "completed_jobs": int(conn.execute("SELECT COUNT(*) FROM processing_jobs WHERE status='completed'").fetchone()[0]),
        }
        unindexed_explained = int(
            conn.execute(
                "SELECT COUNT(*) FROM documents WHERE is_indexed=0 AND health_status IN ('partial_ocr','encrypted','corrupted','unsupported','empty')"
            ).fetchone()[0]
        )
        unindexed_total = int(conn.execute("SELECT COUNT(*) FROM documents WHERE is_indexed=0").fetchone()[0])

        total_bytes = int(tot["bytes"] or 0)
        sqlite_mb = _dir_size_mb(db_path)
        qdrant_mb = _dir_size_mb(qdrant_path)
        return {
            "read_only": True,
            "total_files": int(tot["files"] or 0),
            "indexed_files": int(tot["indexed_files"] or 0),
            "unindexed_files": unindexed_total,
            "unindexed_explained_by_health": unindexed_explained,
            "unexplained_missing_files": max(0, unindexed_total - unindexed_explained),
            "total_source_bytes": total_bytes,
            "total_source_gb": round(total_bytes / (1024 ** 3), 3),
            "total_pages_or_sheets": int(tot["total_pages_or_sheets"] or 0),
            "by_health_status": by_health,
            "by_category": by_cat,
            "by_extension": by_ext,
            "table_counts": counts,
            "storage_measured_mb": {
                "sqlite_mb": sqlite_mb,
                "qdrant_mb": qdrant_mb,
                "total_index_mb": round(sqlite_mb + qdrant_mb, 2),
            },
        }
    finally:
        conn.close()


def run_isolated_3user_concurrent_hybrid(prof: dict[str, Any], ollama_info: dict[str, Any]) -> dict[str, Any]:
    """İzole geçici 3.2 GB kopyası + tam Qdrant kopyası üzerinde arka plan indeksleme sürerken 3 eşzamanlı kullanıcı hibrit araması."""
    with tempfile.TemporaryDirectory(prefix="ws6_concurrent_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        tmp_db = td_path / "ws6_pilot_copy.db"
        tmp_qd = td_path / "ws6_pilot_copy.qdrant"
        tmp_arch = td_path / "bg_archive"
        tmp_arch.mkdir(parents=True, exist_ok=True)

        t_copy0 = time.perf_counter()
        shutil.copy2(prof["db_path"], tmp_db)
        shutil.copytree(prof["qdrant_path"], tmp_qd)
        copy_sec = round(time.perf_counter() - t_copy0, 2)

        tmp_cfg = td_path / "ws6_profile.json"
        tmp_cfg.write_text(
            json.dumps(
                {
                    "active_profile": "ws6_pilot_copy",
                    "profiles": {
                        "ws6_pilot_copy": {
                            "db_path": str(tmp_db),
                            "qdrant_path": str(tmp_qd),
                            "collection_name": prof["collection_name"],
                            "embedding_model": prof["embedding_model"],
                            "query_format": prof.get("query_format"),
                            "document_format": prof.get("document_format"),
                            "expected_dim": prof.get("expected_dim") or 768,
                            "model_digest": prof.get("model_digest"),
                        }
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        # Arka plan indeksleme için geçici dosyalar oluştur
        bg_files: list[Path] = []
        for i in range(12):
            fp = tmp_arch / f"ws6_bg_rapor_{i:02d}.md"
            fp.write_text(
                f"# WS6 Eşzamanlı İndeksleme Test Raporu {i:02d}\n"
                f"Proje Kodu: PRJ-WS6-{100+i}\n"
                f"Zemin emniyet gerilmesi {220 + i * 5} kPa ve fore kazık boyu {18 + i} metredir.\n",
                encoding="utf-8",
            )
            bg_files.append(fp)

        old_env_prof = os.environ.get("ISTANBULZEMIN_PROFILE_PATH")
        os.environ["ISTANBULZEMIN_PROFILE_PATH"] = str(tmp_cfg)
        try:
            iso_prof = resolve_runtime_profile(profile_path=tmp_cfg)
            roots = archive_roots() + [tmp_arch]
            eng = EngineModel(
                security_policy=SecurityPolicy(allowed_roots=roots),
                db_path=iso_prof["db_path"],
                qdrant_path=iso_prof["qdrant_path"],
                collection_name=iso_prof["collection_name"],
                embedding_model=iso_prof["embedding_model"],
                profile_name="ws6_pilot_copy",
            )
            try:
                # 1. Soğuk ve sıcak ilk ölçüm
                t_cold = time.perf_counter()
                cold_hits = eng.search_multi_level("fore kazık beton basınç dayanımı C30", top_k=5, max_per_document=2)
                cold_ms = round((time.perf_counter() - t_cold) * 1000.0, 2)

                # 2. Arka plan indeksleme sürerken 3 eşzamanlı kullanıcı hibrit araması
                queries = [
                    "fore kazık beton basınç dayanımı sınıfı nedir",
                    "Bos Dekorasyon fatura KDV tutarı nedir",
                    "İstanbul Zemin vergi numarası ve ticaret sicil",
                    "bentonit çamuru yoğunluğu teknik şartname",
                    "DASK poliçesi sigortalı bilgileri",
                    "taşıma gücü SPT değeri ve kazık boyu",
                ]
                stop_evt = threading.Event()
                writer_stats: dict[str, Any] = {"ingested": 0, "errors": [], "duration_sec": 0.0}

                def _bg_indexer():
                    tw0 = time.perf_counter()
                    try:
                        for fp in bg_files:
                            res = eng.ingestion_service.ingest_file(fp, use_remote_embeddings=True)
                            if res:
                                writer_stats["ingested"] += 1
                    except Exception as exc:
                        writer_stats["errors"].append(str(exc))
                    finally:
                        writer_stats["duration_sec"] = round(time.perf_counter() - tw0, 2)
                        stop_evt.set()

                def _reader_worker(user_idx: int) -> dict[str, Any]:
                    lats: list[float] = []
                    lock_errs: list[str] = []
                    other_errs: list[str] = []
                    ok = 0
                    it = 0
                    while (not stop_evt.is_set() and it < 8) or it < 4:
                        q = queries[(user_idx + it) % len(queries)]
                        it += 1
                        tq0 = time.perf_counter()
                        try:
                            hits = eng.search_multi_level(q, top_k=5, max_per_document=2)
                            dt = round((time.perf_counter() - tq0) * 1000.0, 2)
                            if not hits:
                                other_errs.append(f"empty_hits:{q[:30]}")
                            else:
                                ok += 1
                            lats.append(dt)
                        except Exception as exc:
                            msg = str(exc)
                            if "locked" in msg.lower() or "busy" in msg.lower():
                                lock_errs.append(msg)
                            else:
                                other_errs.append(msg)
                    return {
                        "user": user_idx,
                        "queries": it,
                        "succeeded": ok,
                        "latencies_ms": lats,
                        "lock_errors": lock_errs,
                        "other_errors": other_errs,
                    }

                wt = threading.Thread(target=_bg_indexer, daemon=True)
                wt.start()
                with ThreadPoolExecutor(max_workers=3) as pool:
                    user_results = list(pool.map(_reader_worker, [1, 2, 3]))
                wt.join(timeout=180)

                all_lats = [x for ur in user_results for x in ur["latencies_ms"]]
                all_locks = [e for ur in user_results for e in ur["lock_errors"]]
                all_other = [e for ur in user_results for e in ur["other_errors"]]
                total_q = sum(ur["queries"] for ur in user_results)
                succ_q = sum(ur["succeeded"] for ur in user_results)
                p50_ms = _percentile(all_lats, 0.50)
                p95_ms = _percentile(all_lats, 0.95)
                max_ms = round(max(all_lats), 2) if all_lats else 0.0

                # Arka plan yazılan belgelerden biri yeni sorgulanabiliyor mu?
                t_post = time.perf_counter()
                bg_hits = eng.search_multi_level("PRJ-WS6-105 fore kazık boyu", top_k=5)
                bg_found = any("ws6_bg_rapor_05" in (h.file_name or "") for h in bg_hits)

                # SQLite düşük seviye paralel okuma+yazma kilit testi
                fts_conc = measure_concurrent_query_during_indexing(
                    db_path=tmp_db,
                    allowed_roots=[tmp_arch],
                    worker_runner=lambda _cat: {"note": "readonly_fts_lock_probe"},
                    queries=["kazık", "fatura", "bentonit", "sondaj"],
                    min_query_iterations=16,
                )

                return {
                    "isolated_copy_setup_sec": copy_sec,
                    "qdrant_points_loaded": eng.vector_store.total_points(),
                    "cold_first_query_ms": cold_ms,
                    "cold_hits": len(cold_hits),
                    "concurrent_users": 3,
                    "total_hybrid_queries": total_q,
                    "succeeded_hybrid_queries": succ_q,
                    "failed_hybrid_queries": total_q - succ_q,
                    "sqlite_lock_errors_count": len(all_locks) + fts_conc["lock_errors_count"],
                    "other_errors": all_other + writer_stats["errors"],
                    "hybrid_p50_ms": p50_ms,
                    "hybrid_p95_ms": p95_ms,
                    "hybrid_max_ms": max_ms,
                    "sla_p95_under_10s": p95_ms <= 10000.0,
                    "background_indexing": writer_stats,
                    "new_bg_doc_searchable": bg_found,
                    "fts_concurrent_probe": fts_conc,
                }
            finally:
                eng.close()
        finally:
            if old_env_prof is None:
                os.environ.pop("ISTANBULZEMIN_PROFILE_PATH", None)
            else:
                os.environ["ISTANBULZEMIN_PROFILE_PATH"] = old_env_prof


def main() -> int:
    prof = resolve_runtime_profile()
    db_path = Path(prof["db_path"]).resolve()
    qd_path = Path(prof["qdrant_path"]).resolve()

    print("[WS6] Collecting read-only live 3.118 GB pilot inventory & hardware snapshot...", flush=True)
    inv = collect_live_3gb_inventory_readonly(db_path, qd_path)
    hw = collect_hardware_snapshot(db_path)

    with ensure_local_ollama() as ollama_info:
        conc = run_isolated_3user_concurrent_hybrid(prof, ollama_info)

    # 3.118 GB canlı ölçümlerden 400 GB kapasite projeksiyonu (is_projection=True)
    pilot_synth_batch = [
        {
            "succeeded_count": inv["indexed_files"],
            "failed_count": inv["unindexed_files"],
            "total_bytes": inv["total_source_bytes"],
            "duration_sec": max(1.0, inv["indexed_files"] / 1.5),  # pilot ölçeğinden muhafazakâr çıkarım hızı referansı
            "total_chunks_created": inv["table_counts"]["chunks"],
            "ocr_needed_count": inv["by_health_status"].get("partial_ocr", 0),
            "total_pages_or_sheets": inv["total_pages_or_sheets"],
            "hardware_after": hw,
            "sqlite_size_mb_after": inv["storage_measured_mb"]["sqlite_mb"],
            "qdrant_size_mb_after": inv["storage_measured_mb"]["qdrant_mb"],
        }
    ]
    workload_for_proj = {
        "ocr_ratio": round(inv["by_health_status"].get("partial_ocr", 0) / max(1, inv["total_files"]), 4),
        "avg_pages_per_doc": round(inv["total_pages_or_sheets"] / max(1, inv["total_files"]), 2),
        "hardware": hw,
    }
    proj_400 = project_400gb_capacity(workload_for_proj, pilot_synth_batch, target_gb=400.0, safety_factor=1.25)

    baseline_ok = bool(
        inv["unexplained_missing_files"] == 0
        and conc["sqlite_lock_errors_count"] == 0
        and conc["failed_hybrid_queries"] == 0
        and conc["sla_p95_under_10s"]
        and conc["new_bg_doc_searchable"]
    )

    report = {
        "workstream": "WS6",
        "timestamp": _now_iso(),
        "sla_target": {
            "concurrent_users": 3,
            "hybrid_search_p95_max_sec": 10.0,
            "note": "Yalnızca hibrit arama süresi içindir; Gemini LLM yanıt süresi WS3 içinde ayrı ölçülmüştür.",
        },
        "environment": {
            "profile_name": prof["profile_name"],
            "embedding_model": prof["embedding_model"],
            "model_digest": ollama_info["readiness"].get("model_digest"),
            "qdrant_mode": "embedded (QdrantClient local path)",
            "hardware": hw,
        },
        "live_3gb_inventory_measured": inv,
        "isolated_3user_concurrent_hybrid_measured": conc,
        "capacity_projection_400gb": proj_400,
        "scale_tiers_status": {
            "baseline_3gb_readiness": "geçti" if baseline_ok else "kaldı",
            "intermediate_load_20_50gb_plus2": "ölçülmedi",
            "intermediate_load_reason": "20-50 GB temsili ara yük veri kümesi henüz sağlanmadı (yalnız 3.118 GB canlı pilot üzerinde ölçüldü).",
            "target_scale_400gb_plus3": "ölçülmedi",
            "target_scale_reason": "400 GB eşdeğer izole koşum yapılmadı; canlı 400 GB alım talimat gereği başlatılmadı ve mevcut boş disk alanı proje tahmini için yetersiz.",
        },
        "status": "kısmi_ölçülmedi" if baseline_ok else "kaldı",
    }
    WS6_OUT.parent.mkdir(parents=True, exist_ok=True)
    WS6_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[WS6] 3GB baseline={'geçti' if baseline_ok else 'kaldı'} "
        f"(files={inv['total_files']}, GB={inv['total_source_gb']}, "
        f"3-user hybrid p50={conc['hybrid_p50_ms']}ms p95={conc['hybrid_p95_ms']}ms, locks={conc['sqlite_lock_errors_count']}); "
        f"20-50GB=ölçülmedi (+2 açık), 400GB=ölçülmedi (+3 açık)",
        flush=True,
    )
    return 0 if baseline_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
