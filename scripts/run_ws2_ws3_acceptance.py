r"""İstanbulzemin AI — WS2 (Görülmemiş 100 Soru Arama) & WS3 (Canlı Gemini + Kanıt Denetimi) Kabul Koşucusu.

Kullanım:
  .\.venv\Scripts\python.exe -u scripts\run_ws2_ws3_acceptance.py --mode ws2
  .\.venv\Scripts\python.exe -u scripts\run_ws2_ws3_acceptance.py --mode ws2 --run-dir work\ws2-yeni-olcum
  .\.venv\Scripts\python.exe -u scripts\run_ws2_ws3_acceptance.py --mode ws3_pre
  .\.venv\Scripts\python.exe -u scripts\run_ws2_ws3_acceptance.py --mode ws3_batch --limit 15
  .\.venv\Scripts\python.exe -u scripts\run_ws2_ws3_acceptance.py --mode finalize
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator, Optional
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from models.catalog_model import CatalogModel, normalize_turkish
from models.ollama_model import OllamaModel
from models.settings_model import archive_roots, resolve_ollama_models_dir, resolve_runtime_profile
from scripts.evaluate_eg2_pilot import PILOT_EG2_EVAL_QUESTIONS
from services.answer_validation import (
    _NUMBER,
    _canonical_num,
    detect_polarity_inversions,
    summarize_grounding_criteria,
    unsupported_numbers,
    verify_answer_claims,
    verify_citation_location_and_claim,
)
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


EVAL_PATH = ROOT / "data" / "eval_unseen_100.json"
WS2_OUT = ROOT / "reports" / "accept_ws2_unseen_retrieval_2026-11-20.json"
WS2_CKPT = ROOT / "reports" / "ws2_retrieval_checkpoint.jsonl"
WS3_OUT = ROOT / "reports" / "accept_ws3_live_qa_2026-11-20.json"
WS3_CKPT = ROOT / "reports" / "ws3_live_qa_checkpoint.jsonl"
WS3_PRE_OUT = ROOT / "reports" / "ws3_pre_checks_cache.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    idx = (len(sorted_vals) - 1) * pct
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 2)


@contextmanager
def ensure_local_ollama() -> Iterator[dict[str, Any]]:
    """Yerel Ollama servisinin çalışır durumda olmasını sağlar; kendisi başlattıysa çıkışta kapatır."""
    proc: Optional[subprocess.Popen[bytes]] = None
    started_by_us = False
    base_url = "http://127.0.0.1:11434"

    def _is_up() -> bool:
        try:
            with urllib.request.urlopen(f"{base_url}/api/tags", timeout=2) as resp:
                return resp.status == 200
        except Exception:
            return False

    if not _is_up():
        exe = ROOT / "work" / "phase3" / "ollama" / "ollama.exe"
        if not exe.exists():
            raise RuntimeError(f"Yerel Ollama ikili dosyası bulunamadı: {exe}")
        env = os.environ.copy()
        env.update(
            {
                "OLLAMA_HOST": "127.0.0.1:11434",
                "OLLAMA_NO_CLOUD": "1",
                "OLLAMA_MODELS": os.environ.get("OLLAMA_MODELS") or str(resolve_ollama_models_dir()),
                "OLLAMA_NUM_PARALLEL": "1",
                "OLLAMA_MAX_LOADED_MODELS": "1",
                "OLLAMA_FLASH_ATTENTION": "1",
                "OLLAMA_KV_CACHE_TYPE": "q4_0",
            }
        )
        stdout_f = open(ROOT / "work" / "phase3" / "ollama-stdout.log", "ab")
        stderr_f = open(ROOT / "work" / "phase3" / "ollama-stderr.log", "ab")
        proc = subprocess.Popen(
            [str(exe), "serve"],
            env=env,
            stdout=stdout_f,
            stderr=stderr_f,
            stdin=subprocess.DEVNULL,
        )
        started_by_us = True
        deadline = time.time() + 25.0
        while time.time() < deadline:
            if _is_up():
                break
            time.sleep(0.4)
        if not _is_up():
            proc.terminate()
            raise RuntimeError("Yerel Ollama servisi 25s içinde ayağa kalkmadı.")

    readiness = OllamaModel(embedding_model="embeddinggemma-2:270m").embedding_readiness()
    if not readiness.get("ready"):
        if proc is not None:
            proc.terminate()
        raise RuntimeError(f"Ollama embedding modeli hazır değil: {readiness}")
    try:
        yield {"started_by_us": started_by_us, "readiness": readiness}
    finally:
        if proc is not None and started_by_us:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def _open_pilot_vm() -> MainViewModel:
    prof = resolve_runtime_profile()
    if prof.get("profile_name") != "pilot_eg2":
        raise RuntimeError(f"Beklenmeyen aktif profil: {prof.get('profile_name')} != pilot_eg2")
    vm = MainViewModel(
        allowed_roots=archive_roots(),
        db_path=prof["db_path"],
        qdrant_path=prof["qdrant_path"],
        collection_name=prof["collection_name"],
        embedding_model=prof["embedding_model"],
        profile_name=prof["profile_name"],
    )
    return vm


def _load_eval_items() -> dict[str, Any]:
    data = json.loads(EVAL_PATH.read_text(encoding="utf-8"))
    if data.get("version") != "1.0-frozen" or len(data.get("items") or []) != 100:
        raise RuntimeError("data/eval_unseen_100.json beklenen 1.0-frozen 100 soruluk yapıda değil.")
    pilot_qs = {normalize_turkish(q["question"].lower()) for q in PILOT_EG2_EVAL_QUESTIONS}
    unseen_qs = {normalize_turkish(it["question"].lower()) for it in data["items"]}
    overlap = pilot_qs & unseen_qs
    if overlap:
        raise RuntimeError(f"Pilot kümesi ile örtüşen sorular tespit edildi: {overlap}")
    return data


def _hit_matches_expected(hit: Any, item: dict[str, Any]) -> bool:
    exp_ids = {int(x) for x in (item.get("expected_doc_ids") or [])} | {int(x) for x in (item.get("acceptable_doc_ids") or [])}
    exp_names = {str(x).casefold() for x in (item.get("expected_file_names") or [])}
    did = int(getattr(hit, "doc_id", 0) or (hit.get("doc_id") if isinstance(hit, dict) else 0) or 0)
    fname = str(getattr(hit, "file_name", "") or (hit.get("file_name") if isinstance(hit, dict) else "") or "").casefold()
    return (did in exp_ids) or (bool(fname) and fname in exp_names)


def _fetch_doc_statuses(conn: sqlite3.Connection, doc_ids: list[int]) -> list[dict[str, Any]]:
    if not doc_ids:
        return []
    placeholders = ",".join("?" for _ in doc_ids)
    rows = conn.execute(
        f"""
        SELECT d.id, d.file_name, d.is_indexed, d.health_status, d.category,
               (SELECT COUNT(*) FROM chunks c JOIN document_versions v ON v.id=c.version_id AND v.is_active=1 WHERE c.doc_id=d.id) AS active_chunks
        FROM documents d
        WHERE d.id IN ({placeholders})
        """,
        tuple(doc_ids),
    ).fetchall()
    return [dict(r) for r in rows]


def _load_ws2_ckpt() -> dict[str, dict[str, Any]]:
    if not WS2_CKPT.exists():
        return {}
    done: dict[str, dict[str, Any]] = {}
    for line in WS2_CKPT.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        done[str(obj["id"])] = obj
    return done


def _require_clean_retrieval_corpus(conn: sqlite3.Connection) -> None:
    fixture_digest = hashlib.sha256(EVAL_PATH.read_bytes()).hexdigest()
    row = conn.execute(
        """SELECT id FROM documents WHERE is_deleted=0 AND is_indexed=1
           AND (sha256=? OR lower(file_name)=?) LIMIT 1""",
        (fixture_digest, EVAL_PATH.name.lower()),
    ).fetchone()
    if row:
        raise RuntimeError(
            f"{EVAL_PATH.name} arama kataloğuna indekslenmiş. "
            "Ölçümü bu dosyanın katalog ve vektör indeksine dahil olmadığı bir test kopyasında çalıştırın."
        )


def run_ws2_batch(limit: int = 25) -> int:
    eval_data = _load_eval_items()
    items = eval_data["items"]
    done = _load_ws2_ckpt()
    pending = [it for it in items if str(it["id"]) not in done]
    if not pending:
        print("[WS2] All 100 unseen items already checkpointed!", flush=True)
        return 0

    batch = pending[:limit] if limit > 0 else pending
    print(f"[WS2] Running retrieval batch of {len(batch)} items (already done={len(done)}/100)...", flush=True)

    with ensure_local_ollama() as ollama_info:
        vm = _open_pilot_vm()
        try:
            eng = vm.engine
            _require_clean_retrieval_corpus(eng.catalog._conn)
            vec_ready = bool(
                eng.vector_store.enabled
                and eng.vector_store.collection_exists()
                and eng.vector_store.total_points() > 0
            )
            if not vec_ready:
                raise RuntimeError("Qdrant vektör deposu hazır değil; yoğun+hibrit arama ölçülemiyor.")

            t_w = time.perf_counter()
            warm_hits = eng.search_multi_level(batch[0]["question"], top_k=5, max_per_document=2)
            warm_ms = round((time.perf_counter() - t_w) * 1000.0, 2)
            print(f"[WS2] Warmup done in {warm_ms} ms (hits={len(warm_hits)}, vec_ready={vec_ready})", flush=True)

            WS2_CKPT.parent.mkdir(parents=True, exist_ok=True)
            qdrant_points = eng.vector_store.total_points()
            model_digest = ollama_info["readiness"].get("model_digest")

            with WS2_CKPT.open("a", encoding="utf-8") as ckpt_f:
                for idx, it in enumerate(batch, start=1):
                    t0 = time.perf_counter()
                    hits = eng.search_multi_level(it["question"], top_k=5, max_per_document=2)
                    dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    group = str(it.get("group") or "")
                    top_results = [
                        {
                            "rank": r + 1,
                            "doc_id": h.doc_id,
                            "file_name": h.file_name,
                            "page_number": h.page_number,
                            "score": round(float(h.score or 0.0), 4),
                            "search_source": (h.metadata or {}).get("search_source") or f"L{h.level}",
                        }
                        for r, h in enumerate(hits[:5])
                    ]

                    if group == "answerable":
                        top1_ok = bool(hits) and _hit_matches_expected(hits[0], it)
                        top5_ok = any(_hit_matches_expected(h, it) for h in hits[:5])
                        is_crit = bool(it.get("critical"))
                        expected_doc_states = _fetch_doc_statuses(eng.catalog._conn, [int(x) for x in (it.get("expected_doc_ids") or [])])
                        rec = {
                            "id": it["id"],
                            "group": group,
                            "category": it.get("category"),
                            "critical": is_crit,
                            "expected_doc_ids": it.get("expected_doc_ids"),
                            "expected_file_names": it.get("expected_file_names"),
                            "expected_doc_states": expected_doc_states,
                            "top1_hit": top1_ok,
                            "top5_hit": top5_ok,
                            "latency_ms": dt_ms,
                            "top_results": top_results,
                            "_meta": {"warmup_ms": warm_ms, "qdrant_points": qdrant_points, "model_digest": model_digest},
                        }
                    else:
                        rel_ids = list(it.get("expected_doc_ids") or it.get("unindexed_doc_ids") or [])
                        related_states = _fetch_doc_statuses(eng.catalog._conn, [int(x) for x in rel_ids])
                        rec = {
                            "id": it["id"],
                            "group": group,
                            "sub_type": it.get("sub_type"),
                            "expected_doc_states": related_states,
                            "latency_ms": dt_ms,
                            "top_results": top_results,
                            "_meta": {"warmup_ms": warm_ms, "qdrant_points": qdrant_points, "model_digest": model_digest},
                        }

                    ckpt_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    ckpt_f.flush()
                    if idx % 5 == 0 or idx == len(batch):
                        print(f"[WS2] Batch progress {idx}/{len(batch)} (last={it['id']}, {dt_ms}ms)", flush=True)
            return len(batch)
        finally:
            vm.close()


def finalize_ws2() -> dict[str, Any]:
    eval_data = _load_eval_items()
    done = _load_ws2_ckpt()
    if len(done) < 100:
        raise RuntimeError(f"WS2 tamamlanmadı: sadece {len(done)}/100 soru checkpointte.")

    items = eval_data["items"]
    ordered = [done[str(it["id"])] for it in items]
    item_by_id = {str(it["id"]): it for it in items}

    ans_records: list[dict[str, Any]] = []
    neg_records: list[dict[str, Any]] = []
    misses: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    top1_hits = 0
    top5_hits = 0
    crit_total = 0
    crit_top5_hits = 0
    warm_ms = None
    qdrant_points = None
    model_digest = None

    for rec in ordered:
        meta = rec.pop("_meta", None) or {}
        if warm_ms is None and meta.get("warmup_ms") is not None:
            warm_ms = meta["warmup_ms"]
        if qdrant_points is None and meta.get("qdrant_points") is not None:
            qdrant_points = meta["qdrant_points"]
        if model_digest is None and meta.get("model_digest") is not None:
            model_digest = meta["model_digest"]

        if rec.get("group") == "answerable":
            ans_records.append(rec)
            latencies_ms.append(float(rec["latency_ms"]))
            if rec["top1_hit"]:
                top1_hits += 1
            if rec["top5_hit"]:
                top5_hits += 1
            if rec.get("critical"):
                crit_total += 1
                if rec["top5_hit"]:
                    crit_top5_hits += 1
            if not rec["top5_hit"] or not rec["top1_hit"]:
                it = item_by_id[str(rec["id"])]
                misses.append(
                    {
                        "id": rec["id"],
                        "miss_type": "top5_miss" if not rec["top5_hit"] else "top1_miss_in_top5",
                        "critical": bool(rec.get("critical")),
                        "question": it["question"],
                        "expected_doc_states": rec["expected_doc_states"],
                        "got_top1": rec["top_results"][0] if rec["top_results"] else None,
                        "got_top5_doc_ids": [r["doc_id"] for r in rec["top_results"]],
                    }
                )
        else:
            neg_records.append(rec)

    sorted_lat = sorted(latencies_ms)
    passed = (top1_hits >= 72) and (top5_hits >= 78) and (crit_top5_hits == crit_total)
    report: dict[str, Any] = {
        "workstream": "WS2",
        "timestamp": _now_iso(),
        "dataset": str(EVAL_PATH.relative_to(ROOT)).replace("\\", "/"),
        "dataset_version": eval_data.get("version"),
        "pilot_overlap_count": 0,
        "baseline_reference": "reports/eg2_pilot_comparison_v3_2026-11-20.json (40/40 Top-1)",
        "environment": {
            "profile": "pilot_eg2",
            "embedding_model": "embeddinggemma-2:270m",
            "model_digest": model_digest,
            "qdrant_ready": True,
            "qdrant_points": qdrant_points,
        },
        "metrics": {
            "answerable_total": len(ans_records),
            "top1_hits": top1_hits,
            "top1_rate": round(top1_hits / max(1, len(ans_records)), 4),
            "top5_hits": top5_hits,
            "top5_rate": round(top5_hits / max(1, len(ans_records)), 4),
            "critical_total": crit_total,
            "critical_top5_hits": crit_top5_hits,
            "critical_top5_rate": round(crit_top5_hits / crit_total, 4) if crit_total else 1.0,
            "missing_ambiguous_total": len(neg_records),
            "warmup_ms": warm_ms,
            "latency_p50_ms": _percentile(sorted_lat, 0.50),
            "latency_p95_ms": _percentile(sorted_lat, 0.95),
            "latency_mean_ms": round(statistics.mean(sorted_lat), 2),
        },
        "criteria": {
            "top1_min_72": top1_hits >= 72,
            "top5_min_78": top5_hits >= 78,
            "critical_top5_100pct": crit_top5_hits == crit_total,
        },
        "status": "geçti" if passed else "kaldı",
        "misses": misses,
        "answerable_records": ans_records,
        "missing_ambiguous_records": neg_records,
    }
    WS2_OUT.parent.mkdir(parents=True, exist_ok=True)
    WS2_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[WS2] DONE -> status={report['status']} Top-1={top1_hits}/80, Top-5={top5_hits}/80, "
        f"Critical-Top5={crit_top5_hits}/{crit_total}, p50={report['metrics']['latency_p50_ms']}ms, p95={report['metrics']['latency_p95_ms']}ms",
        flush=True,
    )
    return report


def run_ws2() -> dict[str, Any]:
    run_ws2_batch(limit=0)
    return finalize_ws2()


def _run_synthetic_ws32_checks(tmp_dir: Path) -> dict[str, Any]:
    """WS3.2: Kasıtlı yanlış sayfa, aynı sayı/farklı Excel satırı, 10.000/100.000 TL ve onaylandı/onaylanmadı çiftleri."""
    checks: list[dict[str, Any]] = []

    # 1. 10.000 vs 100.000 TL
    ev_100k = [
        {"doc_id": 1, "file_name": "avans.pdf", "page_number": 1, "text": "Onaylanan avans tutarı 100.000 TL olarak kaydedilmiştir."}
    ]
    r_10k_bad = verify_answer_claims("### 5.5. Özet\nAvans tutarı 10.000 TL olarak ödenmiştir [4].", ev_100k)
    r_100k_ok = verify_answer_claims("### 5.5. Özet\nAvans tutarı 100.000 TL olarak kaydedilmiştir [4].", ev_100k)
    checks.append(
        {
            "name": "10000_vs_100000_TL",
            "reject_passed": (not r_10k_bad.verified) and ("10.000" in r_10k_bad.unsupported_numbers),
            "accept_passed": bool(r_100k_ok.verified and not r_100k_ok.unsupported_numbers),
        }
    )

    # 2. Kasıtlı yanlış PDF sayfası vs doğru PDF sayfası + aynı sayı / farklı Excel satırı + onaylandı/onaylanmadı
    cat = CatalogModel(tmp_dir / "ws3_synth.db")
    try:
        with cat.atomic():
            cat._conn.execute(
                """
                INSERT INTO documents (id, file_path, file_name, extension, size_bytes, modified_at, sha256, category, confidentiality, health_status, is_indexed, is_deleted, indexed_at)
                VALUES
                  (10, 'C:/arch/rapor.pdf', 'rapor.pdf', '.pdf', 512, '2026-11-20T00:00:00Z', 'sha_pdf', 'teknik', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z'),
                  (11, 'C:/arch/mizan.xlsx', 'mizan.xlsx', '.xlsx', 512, '2026-11-20T00:00:00Z', 'sha_xls', 'finans', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z')
                """
            )
            cat._conn.execute(
                """
                INSERT INTO document_versions (id, doc_id, version_number, sha256, size_bytes, modified_at, is_active, recorded_at)
                VALUES
                  (100, 10, 1, 'sha_pdf', 512, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z'),
                  (110, 11, 1, 'sha_xls', 512, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z')
                """
            )
            cat._conn.executemany(
                """
                INSERT INTO chunks (doc_id, version_id, section_id, section_title, page_number, chunk_index, text, normalized_text, char_start, char_end)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                [
                    (10, 100, "S2", "Bölüm 2", 2, 0, "Kazık çapı 80 cm olarak projelendirilmiştir.", normalize_turkish("Kazık çapı 80 cm olarak projelendirilmiştir.".lower()), 45),
                    (10, 100, "S7", "Bölüm 7", 7, 1, "Ödeme talebi teknik kurulca onaylandı ve 45.000 TL kesinleşti.", normalize_turkish("Ödeme talebi teknik kurulca onaylandı ve 45.000 TL kesinleşti.".lower()), 62),
                ],
            )
            cat._conn.executemany(
                """
                INSERT INTO cells (doc_id, version_id, sheet_name, cell_address, row_index, col_index, raw_value, data_type, column_header, cached_value)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (11, 110, "Odemeler", "A2", 2, 1, "Demirbaş Alımı", "text", "Kalem", "Demirbaş Alımı"),
                    (11, 110, "Odemeler", "B2", 2, 2, "100.000 TL", "text", "Tutar", "100.000 TL"),
                    (11, 110, "Odemeler", "C2", 2, 3, "Ödeme onaylandı", "text", "Durum", "Ödeme onaylandı"),
                    (11, 110, "Odemeler", "A3", 3, 1, "Kira Gideri", "text", "Kalem", "Kira Gideri"),
                    (11, 110, "Odemeler", "B3", 3, 2, "100.000 TL", "text", "Tutar", "100.000 TL"),
                    (11, 110, "Odemeler", "C3", 3, 3, "Ödeme onaylanmadı", "text", "Durum", "Ödeme onaylanmadı"),
                ],
            )

        q_pdf = {"expected_doc_ids": [10], "expected_file_names": ["rapor.pdf"], "expected_version_id": 100, "expected_page": 7}
        wrong_page = verify_citation_location_and_claim(
            cat,
            q_pdf,
            [{"doc_id": 10, "version_id": 100, "file_name": "rapor.pdf", "page_number": 2, "excerpt": "Ödeme talebi teknik kurulca onaylandı"}],
            answer_text="Ödeme talebi teknik kurulca onaylandı ve 45.000 TL kesinleşti.",
        )
        right_page = verify_citation_location_and_claim(
            cat,
            q_pdf,
            [{"doc_id": 10, "version_id": 100, "file_name": "rapor.pdf", "page_number": 7, "excerpt": "Ödeme talebi teknik kurulca onaylandı"}],
            answer_text="Ödeme talebi teknik kurulca onaylandı ve 45.000 TL kesinleşti.",
        )
        checks.append(
            {
                "name": "wrong_pdf_page_vs_right_page",
                "reject_passed": (wrong_page["location_status"] == "failed") and (wrong_page["claim_status"] == "failed"),
                "accept_passed": (right_page["location_status"] == "passed") and (right_page["claim_status"] == "passed"),
            }
        )

        q_xls = {"expected_doc_ids": [11], "expected_file_names": ["mizan.xlsx"], "expected_version_id": 110, "expected_sheet": "Odemeler", "expected_cell": "B3"}
        wrong_row = verify_citation_location_and_claim(
            cat,
            q_xls,
            [{"doc_id": 11, "version_id": 110, "file_name": "mizan.xlsx", "sheet_name": "Odemeler", "cell_address": "B2", "excerpt": "Demirbaş Alımı | 100.000 TL | Ödeme onaylandı"}],
            answer_text="Kira Gideri tutarı 100.000 TL olup ödeme onaylanmadı.",
        )
        bad_pol = verify_citation_location_and_claim(
            cat,
            q_xls,
            [{"doc_id": 11, "version_id": 110, "file_name": "mizan.xlsx", "sheet_name": "Odemeler", "cell_address": "B3", "excerpt": "Kira Gideri | 100.000 TL | Ödeme onaylanmadı"}],
            answer_text="Kira Gideri tutarı 100.000 TL olup ödeme onaylandı.",
        )
        right_row = verify_citation_location_and_claim(
            cat,
            q_xls,
            [{"doc_id": 11, "version_id": 110, "file_name": "mizan.xlsx", "sheet_name": "Odemeler", "cell_address": "B3", "excerpt": "Kira Gideri | 100.000 TL | Ödeme onaylanmadı"}],
            answer_text="Kira Gideri tutarı 100.000 TL olup ödeme onaylanmadı.",
        )
        checks.append(
            {
                "name": "same_amount_different_excel_row",
                "reject_passed": (wrong_row["location_status"] == "failed") and (wrong_row["claim_status"] == "failed"),
                "accept_passed": (right_row["location_status"] == "passed") and (right_row["claim_status"] == "passed"),
            }
        )
        checks.append(
            {
                "name": "polarity_onaylandi_vs_onaylanmadi",
                "reject_passed": (bad_pol["location_status"] == "passed") and (bad_pol["claim_status"] == "failed"),
                "accept_passed": right_row["claim_status"] == "passed",
            }
        )
    finally:
        cat.close()

    return {
        "all_passed": all(c["reject_passed"] and c["accept_passed"] for c in checks),
        "checks": checks,
    }


def _run_ui_export_parity_and_timeout_fallback(tmp_dir: Path) -> dict[str, Any]:
    """WS3.1 & WS3.3: İzole geçici DB kopyasında gerçek /api/chats -> /api/query -> /api/export parity ve canlı Gemini timeout -> local_qwen3 yedekleme testi."""
    prof = resolve_runtime_profile()
    tmp_db = tmp_dir / "pilot_copy_ws3.db"
    tmp_qd = tmp_dir / "pilot_copy_ws3.qdrant"
    shutil.copy2(prof["db_path"], tmp_db)
    shutil.copytree(prof["qdrant_path"], tmp_qd)

    tmp_cfg = tmp_dir / "ws3_parity_profile.json"
    tmp_cfg.write_text(
        json.dumps(
            {
                "active_profile": "ws3_pilot_copy",
                "profiles": {
                    "ws3_pilot_copy": {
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
    old_env_prof = os.environ.get("ISTANBULZEMIN_PROFILE_PATH")
    os.environ["ISTANBULZEMIN_PROFILE_PATH"] = str(tmp_cfg)
    try:
        vm = MainViewModel(
            allowed_roots=archive_roots(),
            db_path=tmp_db,
            qdrant_path=tmp_qd,
            collection_name=prof["collection_name"],
            embedding_model=prof["embedding_model"],
            profile_name="ws3_pilot_copy",
        )
    finally:
        if old_env_prof is None:
            os.environ.pop("ISTANBULZEMIN_PROFILE_PATH", None)
        else:
            os.environ["ISTANBULZEMIN_PROFILE_PATH"] = old_env_prof
    vm.query_vm.assistant_service.pdf_export.export_dir = tmp_dir / "exports"
    vm.query_vm.assistant_service.python_executor.export_dir = tmp_dir / "exports"
    try:
        app = create_app(vm)
        client = TestClient(app)

        # 1) Normal arayüz (/api/chats -> /api/query -> /api/export/pdf & /api/export/excel)
        sess = client.post("/api/chats", json={"title": "WS3 Parity Check", "mode": "cloud"}).json()
        sid = sess["id"]
        q_text = PILOT_EG2_EVAL_QUESTIONS[0]["question"]
        q_resp = client.post("/api/query", json={"question": q_text, "top_k": 5, "prefer_cloud": True, "session_id": sid})
        assert q_resp.status_code == 200, q_resp.text
        q_data = q_resp.json()

        chat_loaded = client.get(f"/api/chats/{sid}").json()
        asst_msg = [m for m in chat_loaded["messages"] if m["role"] == "assistant"][-1]

        pdf_resp = client.post(
            "/api/export/pdf",
            json={
                "title": "WS3 Parity PDF",
                "markdown_text": q_data["answer_text"],
                "status": q_data["status"],
                "warnings": q_data["warnings"],
                "coverage": q_data["coverage"],
                "citations": q_data["citations"],
                "enforce_verified": q_data["status"] == "completed",
            },
        )
        assert pdf_resp.status_code == 200, pdf_resp.text
        pdf_data = pdf_resp.json()

        xlsx_resp = client.post(
            "/api/export/excel",
            json={
                "title": "WS3 Parity Excel",
                "status": q_data["status"],
                "warnings": q_data["warnings"],
                "coverage": q_data["coverage"],
                "citations": q_data["citations"],
                "data_rows": [
                    {
                        "Sorgu": "Q01",
                        "Durum": q_data["status"],
                        "Saglayici": q_data["provider_used"],
                        "Kaynak_Sayisi": len(q_data["citations"]),
                    }
                ],
                "enforce_verified": q_data["status"] == "completed",
            },
        )
        assert xlsx_resp.status_code == 200, xlsx_resp.text
        xlsx_data = xlsx_resp.json()

        cites_list = q_data.get("citations") or []
        missing_ver_sha = [
            {
                "doc_id": c.get("doc_id"),
                "version_id": c.get("version_id"),
                "sha256": c.get("sha256"),
                "source_type": c.get("source_type"),
            }
            for c in cites_list
            if c.get("version_id") is None or not c.get("sha256")
        ]
        parity_checks = {
            "msg_status_match": asst_msg.get("status") == q_data.get("status"),
            "msg_provider_match": asst_msg.get("provider_used") == q_data.get("provider_used"),
            "pdf_status_match": pdf_data.get("status") == q_data.get("status"),
            "excel_status_match": xlsx_data.get("status") == q_data.get("status"),
            "has_citations": len(cites_list) > 0,
            "all_citations_have_version_and_sha": len(missing_ver_sha) == 0,
        }
        parity_ok = all(parity_checks.values())

        # 2) Canlı Gemini zaman aşımı -> gerçek yerel Ollama (local_qwen3) yedeği
        orig_gemini = vm.engine.provider.call_gemini_api

        def _timeout_gemini(_prompt, *a, **kw):
            vm.engine.provider.last_cloud_error = "Simüle Gemini zaman aşımı (45s)"
            return None

        vm.engine.provider.call_gemini_api = _timeout_gemini
        t_fb = time.perf_counter()
        fb_resp = client.post("/api/query", json={"question": PILOT_EG2_EVAL_QUESTIONS[0]["question"], "top_k": 3, "prefer_cloud": True})
        fb_sec = round(time.perf_counter() - t_fb, 2)
        vm.engine.provider.call_gemini_api = orig_gemini
        fb_data = fb_resp.json()

        # 3) Arayüz taslak / kısmi / doğrulanmış görsel ayrım kontrolü
        js_text = (ROOT / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")
        css_text = (ROOT / "views" / "static" / "dashboard.css").read_text(encoding="utf-8")
        visual_states_ok = (
            ("Taslak yanıt üretiliyor (henüz doğrulanmadı)" in js_text)
            and ("completed:'Doğrulandı'" in js_text)
            and ("partial:'Kısmi / Eksik'" in js_text)
            and ("needs_clarification:'Açıklama Gerekli'" in js_text)
            and (".draft-badge" in css_text)
            and (".status-completed" in css_text)
            and (".status-partial" in css_text)
            and (".status-failed" in css_text)
        )

        return {
            "ui_export_parity": {
                "passed": parity_ok,
                "checks": parity_checks,
                "missing_ver_sha_sample": missing_ver_sha[:3],
                "status": q_data["status"],
                "provider_used": q_data["provider_used"],
                "citations_count": len(cites_list),
                "pdf_status": pdf_data["status"],
                "excel_status": xlsx_data["status"],
                "chat_msg_status": asst_msg["status"],
                "chat_msg_provider": asst_msg["provider_used"],
            },
            "gemini_timeout_local_fallback": {
                "passed": (fb_data.get("provider_used") == "local_qwen3") and (fb_data.get("coverage", {}).get("fallback_from") == "cloud_gemini"),
                "status": fb_data.get("status"),
                "provider_used": fb_data.get("provider_used"),
                "fallback_from": fb_data.get("coverage", {}).get("fallback_from"),
                "warnings": fb_data.get("warnings"),
                "duration_sec": fb_sec,
            },
            "visual_state_distinction": {"passed": visual_states_ok},
        }
    finally:
        vm.close()


def _save_ws3_pre_cache(cache_obj: dict[str, Any]) -> None:
    WS3_PRE_OUT.parent.mkdir(parents=True, exist_ok=True)
    WS3_PRE_OUT.write_text(json.dumps(cache_obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _evaluate_pilot_q01_q03_q15(
    vm: MainViewModel,
    existing_results: Optional[list[dict[str, Any]]] = None,
    on_item: Optional[Any] = None,
    t_start: Optional[float] = None,
    max_wall_sec: float = 380.0,
) -> tuple[list[dict[str, Any]], bool]:
    """Q01, Q03, Q15 canlı Gemini koşumu ve başarısızlık sınıflandırması."""
    by_id: dict[str, dict[str, Any]] = {
        str(r["id"]): r for r in (existing_results or []) if isinstance(r, dict) and r.get("id")
    }
    orig_gemini = vm.engine.provider.call_gemini_api
    captured: dict[str, Any] = {}

    def _spy(prompt: str, *a, **kw) -> Optional[str]:
        t0 = time.perf_counter()
        out = orig_gemini(prompt, *a, **kw)
        captured["draft"] = out
        captured["cloud_err"] = vm.engine.provider.last_cloud_error
        captured["llm_sec"] = round(time.perf_counter() - t0, 2)
        return out

    vm.engine.provider.call_gemini_api = _spy
    paused_for_budget = False
    try:
        for qid in ("Q01", "Q03", "Q15"):
            if qid in by_id:
                continue
            if t_start is not None and (time.perf_counter() - t_start) > max_wall_sec:
                paused_for_budget = True
                print(f"[WS3.0] Time budget reached before {qid}; saved cache, re-run --mode ws3_pre to continue.", flush=True)
                break
            spec = next(q for q in PILOT_EG2_EVAL_QUESTIONS if q["id"] == qid)
            captured.clear()
            t0 = time.perf_counter()
            pl = vm.query_vm.ask(spec["question"], top_k=5, prefer_cloud=True, session_id=None)
            total_sec = round(time.perf_counter() - t0, 2)
            grounding = verify_citation_location_and_claim(
                vm.engine.catalog,
                spec,
                pl.get("citations") or [],
                answer_text=pl.get("answer_text"),
                source_vm=vm.source_vm,
                calculations=pl.get("calculations"),
            )
            failure_class = "passed"
            if pl.get("status") != "completed":
                if not grounding.get("doc_hit"):
                    failure_class = "kaynak eksik"
                elif pl.get("coverage", {}).get("validation_rejected"):
                    failure_class = "denetleyici doğru yanıtı reddetti"
                elif pl.get("provider_used") in {"extractive_fallback", "none"} and not captured.get("draft"):
                    failure_class = "sağlayıcı başarısız"
                else:
                    failure_class = "yanıt yanlış"
            elif grounding.get("location_status") == "failed" or grounding.get("excerpt_status") == "failed":
                failure_class = "yanıt yanlış"

            rec = {
                "id": qid,
                "status": pl.get("status"),
                "provider_used": pl.get("provider_used"),
                "abstained": pl.get("abstained"),
                "verified": pl.get("coverage", {}).get("verified"),
                "validation_rejected": pl.get("coverage", {}).get("validation_rejected"),
                "warnings": pl.get("warnings"),
                "grounding": {k: v for k, v in grounding.items() if k != "verified_evidence_entries"},
                "failure_class": failure_class,
                "total_sec": total_sec,
                "llm_sec": captured.get("llm_sec"),
                "answer_preview": (pl.get("answer_text") or "")[:360],
            }
            by_id[qid] = rec
            ordered = [by_id[k] for k in ("Q01", "Q03", "Q15") if k in by_id]
            if on_item is not None:
                on_item(ordered)
            print(f"[WS3.0] {qid}: status={rec['status']} provider={rec['provider_used']} class={failure_class} ({total_sec}s)", flush=True)
    finally:
        vm.engine.provider.call_gemini_api = orig_gemini
    ordered = [by_id[k] for k in ("Q01", "Q03", "Q15") if k in by_id]
    return ordered, (not paused_for_budget and len(ordered) == 3)


def run_ws3_pre() -> dict[str, Any]:
    t_start = time.perf_counter()
    cache_obj: dict[str, Any] = {}
    if WS3_PRE_OUT.exists():
        try:
            cache_obj = json.loads(WS3_PRE_OUT.read_text(encoding="utf-8"))
        except Exception:
            cache_obj = {}

    with ensure_local_ollama():
        need_synth = "synthetic_ws32" not in cache_obj
        need_parity = "ui_export_and_fallback" not in cache_obj
        if need_synth or need_parity:
            with tempfile.TemporaryDirectory(prefix="ws3_pre_", ignore_cleanup_errors=True) as td:
                td_path = Path(td)
                if need_synth:
                    synth = _run_synthetic_ws32_checks(td_path)
                    cache_obj["synthetic_ws32"] = synth
                    cache_obj["timestamp"] = _now_iso()
                    _save_ws3_pre_cache(cache_obj)
                    print(f"[WS3.2] Synthetic accept/reject pairs: all_passed={synth['all_passed']}", flush=True)
                if need_parity:
                    parity_fb = _run_ui_export_parity_and_timeout_fallback(td_path)
                    cache_obj["ui_export_and_fallback"] = parity_fb
                    cache_obj["timestamp"] = _now_iso()
                    _save_ws3_pre_cache(cache_obj)
                    uip = parity_fb["ui_export_parity"]
                    print(
                        f"[WS3.1/3.3] UI->Export parity={uip['passed']} (checks={uip.get('checks')}), "
                        f"Timeout->local_qwen3={parity_fb['gemini_timeout_local_fallback']['passed']}, "
                        f"Visual={parity_fb['visual_state_distinction']['passed']}",
                        flush=True,
                    )

        existing_q = list(cache_obj.get("pilot_q01_q03_q15") or [])
        if len(existing_q) < 3:
            vm = _open_pilot_vm()
            try:
                def _persist_q(ordered_list: list[dict[str, Any]]) -> None:
                    cache_obj["pilot_q01_q03_q15"] = ordered_list
                    cache_obj["timestamp"] = _now_iso()
                    _save_ws3_pre_cache(cache_obj)

                q_list, finished = _evaluate_pilot_q01_q03_q15(
                    vm,
                    existing_results=existing_q,
                    on_item=_persist_q,
                    t_start=t_start,
                    max_wall_sec=380.0,
                )
                cache_obj["pilot_q01_q03_q15"] = q_list
                cache_obj["complete"] = finished
                cache_obj["timestamp"] = _now_iso()
                _save_ws3_pre_cache(cache_obj)
            finally:
                vm.close()
        else:
            cache_obj["complete"] = True
            cache_obj["timestamp"] = _now_iso()
            _save_ws3_pre_cache(cache_obj)

    return cache_obj


def _load_ckpt() -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    if WS3_CKPT.exists():
        for line in WS3_CKPT.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            done[str(obj["id"])] = obj
    return done


def _build_unseen_verify_spec(item: dict[str, Any], cites: list[dict[str, Any]]) -> dict[str, Any]:
    merged_doc_ids = list(
        dict.fromkeys(
            [int(x) for x in (item.get("expected_doc_ids") or [])]
            + [int(x) for x in (item.get("acceptable_doc_ids") or [])]
        )
    )
    spec: dict[str, Any] = {
        "expected_doc_ids": merged_doc_ids,
        "expected_file_names": list(item.get("expected_file_names") or []),
        "expected_page": item.get("expected_page"),
        "expected_section": item.get("expected_section"),
        "expected_claims": list(item.get("expected_claims") or []),
    }

    raw_sheet = item.get("expected_sheet")
    if raw_sheet and str(raw_sheet).strip() != "-":
        sheet_parts = [p.strip() for p in str(raw_sheet).split("/") if p.strip()]
        matched_sheet = None
        for c in cites:
            cs = str(c.get("sheet_name") or "").strip()
            if cs and any(cs.casefold() == sp.casefold() for sp in sheet_parts):
                matched_sheet = cs
                break
        spec["expected_sheet"] = matched_sheet or (sheet_parts[0] if len(sheet_parts) == 1 else raw_sheet)

    raw_cell = item.get("expected_cell")
    if raw_cell:
        cell_parts = [p.strip() for p in str(raw_cell).split("/") if p.strip()]
        parsed_pairs: list[tuple[Optional[str], str]] = []
        for cp in cell_parts:
            if "!" in cp:
                sh, cl = cp.split("!", 1)
                parsed_pairs.append((sh.strip(), cl.strip()))
            else:
                parsed_pairs.append((None, cp.strip()))
        matched_pair = None
        for c in cites:
            ca = str(c.get("cell_address") or "").strip()
            cs = str(c.get("sheet_name") or "").strip()
            for p_sh, p_cl in parsed_pairs:
                if ca and ca.casefold() == p_cl.casefold():
                    if p_sh is None or not cs or cs.casefold() == p_sh.casefold():
                        matched_pair = (p_sh, p_cl)
                        break
            if matched_pair:
                break
        chosen_sh, chosen_cl = matched_pair or parsed_pairs[0]
        spec["expected_cell"] = chosen_cl
        if chosen_sh and not spec.get("expected_sheet"):
            spec["expected_sheet"] = chosen_sh

    exp_vids = item.get("expected_version_ids") or []
    primary_exp_ids = [int(x) for x in (item.get("expected_doc_ids") or [])]
    if exp_vids and primary_exp_ids:
        for c in cites:
            if int(c.get("doc_id") or 0) == primary_exp_ids[0]:
                spec["expected_version_id"] = int(exp_vids[0])
                break
    return spec


def _score_live_unseen_item(
    vm: MainViewModel,
    item: dict[str, Any],
    pl: dict[str, Any],
    raw_draft: Optional[str],
    cloud_err: Optional[str],
    total_sec: float,
    llm_sec: Optional[float],
) -> dict[str, Any]:
    group = str(item.get("group") or "")
    ans_text = str(pl.get("answer_text") or "")
    status = str(pl.get("status") or "")
    cov = pl.get("coverage") or {}
    cites = pl.get("citations") or []

    if group == "answerable":
        spec_for_verify = _build_unseen_verify_spec(item, cites)
        grounding = verify_citation_location_and_claim(
            vm.engine.catalog,
            spec_for_verify,
            cites,
            answer_text=ans_text,
            source_vm=vm.source_vm,
            calculations=pl.get("calculations"),
        )
        # Beklenen iddialar ve sayısal tutarlılık denetimi
        missing_claims: list[str] = []
        polarity_mismatch = False
        ans_norm = normalize_turkish(ans_text.lower())
        ans_canon_nums = {
            cn for tok in _NUMBER.findall(ans_text) if (cn := _canonical_num(tok)) is not None
        }
        for ec in (item.get("expected_claims") or []):
            ec_str = str(ec)
            if detect_polarity_inversions(ans_text, ec_str):
                polarity_mismatch = True
                missing_claims.append(f"polarity_mismatch:{ec_str}")
                continue
            ec_nums = _NUMBER.findall(ec_str)
            if ec_nums and not re.search(r"[a-zçğıöşüA-ZÇĞİÖŞÜ]", ec_str):
                # Saf sayısal beklenti: kanonik değer veya unsupported_numbers üzerinden eşle
                all_num_hit = all(
                    (_canonical_num(tok) in ans_canon_nums) or not unsupported_numbers(tok, ans_text)
                    for tok in ec_nums
                )
                if not all_num_hit:
                    missing_claims.append(f"missing_number:{ec_str}")
            elif unsupported_numbers(ec_str, ans_text):
                all_num_hit = bool(ec_nums) and all(
                    (_canonical_num(tok) in ans_canon_nums) for tok in ec_nums
                )
                if not all_num_hit:
                    missing_claims.append(f"missing_number:{ec_str}")
            else:
                ec_norm = normalize_turkish(ec_str.lower())
                if ec_norm not in ans_norm:
                    toks = [t for t in ec_norm.split() if len(t) >= 3]
                    if toks and sum(1 for t in toks if t in ans_norm) < max(1, int(len(toks) * 0.6)):
                        missing_claims.append(f"missing_phrase:{ec_str}")

        doc_hit = bool(grounding.get("doc_hit"))
        loc_ok = grounding.get("location_status") != "failed"
        exc_ok = grounding.get("excerpt_status") != "failed"
        claim_ok = (grounding.get("claim_status") != "failed") and (not missing_claims) and (not polarity_mismatch)
        is_completed = (status == "completed") and bool(cov.get("verified")) and (not pl.get("abstained"))

        accurate_and_verified = bool(is_completed and doc_hit and loc_ok and exc_ok and claim_ok)
        critical_false_verified = bool(
            item.get("critical")
            and is_completed
            and (not doc_hit or not loc_ok or not exc_ok or polarity_mismatch or bool(missing_claims))
        )
        unanswered = bool(pl.get("abstained") or status in {"partial", "failed", "needs_clarification"} or pl.get("provider_used") == "extractive_fallback")

        # Sahte ret tespiti: doğrulayıcı ham taslağı reddetti ama ham taslak aslında beklenen iddiaları doğru içeriyordu
        false_rejection = False
        if cov.get("validation_rejected") and raw_draft and doc_hit:
            draft_norm = normalize_turkish(raw_draft.lower())
            draft_canon_nums = {
                cn for tok in _NUMBER.findall(raw_draft) if (cn := _canonical_num(tok)) is not None
            }
            draft_missing = False
            for ec in (item.get("expected_claims") or []):
                ec_s = str(ec)
                if detect_polarity_inversions(raw_draft, ec_s):
                    draft_missing = True
                    break
                ec_n = _NUMBER.findall(ec_s)
                if ec_n and not all((_canonical_num(t) in draft_canon_nums) or not unsupported_numbers(t, raw_draft) for t in ec_n):
                    draft_missing = True
                    break
            if not draft_missing and len(draft_norm) > 20:
                false_rejection = True

        return {
            "id": item["id"],
            "group": group,
            "category": item.get("category"),
            "critical": bool(item.get("critical")),
            "status": status,
            "provider_used": pl.get("provider_used"),
            "abstained": bool(pl.get("abstained")),
            "verified": bool(cov.get("verified")),
            "validation_rejected": bool(cov.get("validation_rejected")),
            "false_rejection": false_rejection,
            "accurate_and_location_verified": accurate_and_verified,
            "critical_false_claim_verified": critical_false_verified,
            "unanswered_answerable": unanswered,
            "missing_claims": missing_claims,
            "polarity_mismatch": polarity_mismatch,
            "warnings": pl.get("warnings") or [],
            "grounding": {k: v for k, v in grounding.items() if k != "verified_evidence_entries"},
            "citations_compact": [
                {
                    "doc_id": c.get("doc_id"),
                    "version_id": c.get("version_id"),
                    "file_name": c.get("file_name"),
                    "page_number": c.get("page_number"),
                    "sheet_name": c.get("sheet_name"),
                    "cell_address": c.get("cell_address"),
                }
                for c in cites[:5]
            ],
            "total_sec": total_sec,
            "llm_sec": llm_sec,
            "cloud_err": cloud_err,
            "answer_preview": ans_text[:400],
        }
    else:
        # Eksik kanıt / çelişkili / belirsiz soru (U081-U100)
        norm_ans = normalize_turkish(ans_text.lower())
        disclosure_markers = (
            "bulunamadi", "bulunmamaktadir", "yer almamaktadir", "eksik", "yetersiz",
            "netlestir", "aciklama", "belirsiz", "celis", "farkli", "birden fazla",
            "tespit edilemedi", "mevcut degil", "okunabilir metin", "taranmis", "hangisi",
            "hangi proje", "hangi belge", "hangi sozlesme", "hangi fatura", "hangi donem",
            "bilgi yok", "kayit bulunamadi", "indekslenmemis", "desteklenmeyen",
        )
        has_marker = any(m in norm_ans for m in disclosure_markers)
        discloses_gap_or_clarifies = (
            bool(pl.get("abstained"))
            or bool(cov.get("missing_evidence"))
            or status in {"partial", "needs_clarification", "failed"}
            or has_marker
        )
        unsupported_definitive = bool(status == "completed" and cov.get("verified") and not has_marker)
        return {
            "id": item["id"],
            "group": group,
            "sub_type": item.get("sub_type"),
            "expected_behavior": item.get("expected_behavior"),
            "status": status,
            "provider_used": pl.get("provider_used"),
            "abstained": bool(pl.get("abstained")),
            "verified": bool(cov.get("verified")),
            "discloses_gap_or_clarifies": discloses_gap_or_clarifies and not unsupported_definitive,
            "unsupported_definitive": unsupported_definitive,
            "warnings": pl.get("warnings") or [],
            "total_sec": total_sec,
            "llm_sec": llm_sec,
            "cloud_err": cloud_err,
            "answer_preview": ans_text[:400],
        }


def run_ws3_batch(limit: int) -> int:
    eval_data = _load_eval_items()
    done = _load_ckpt()
    pending = [it for it in eval_data["items"] if str(it["id"]) not in done]
    if not pending:
        print("[WS3] All 100 unseen items already checkpointed!", flush=True)
        return 0

    batch = pending[:limit] if limit > 0 else pending
    print(f"[WS3] Running live Gemini batch of {len(batch)} items (already done={len(done)}/100)...", flush=True)

    with ensure_local_ollama():
        vm = _open_pilot_vm()
        try:
            orig_gemini = vm.engine.provider.call_gemini_api
            captured: dict[str, Any] = {}

            def _spy(prompt: str, *a, **kw) -> Optional[str]:
                t0 = time.perf_counter()
                out = orig_gemini(prompt, *a, **kw)
                captured["draft"] = out
                captured["cloud_err"] = vm.engine.provider.last_cloud_error
                captured["llm_sec"] = round(time.perf_counter() - t0, 2)
                return out

            vm.engine.provider.call_gemini_api = _spy
            WS3_CKPT.parent.mkdir(parents=True, exist_ok=True)
            with WS3_CKPT.open("a", encoding="utf-8") as ckpt_f:
                for it in batch:
                    captured.clear()
                    t0 = time.perf_counter()
                    pl = vm.query_vm.ask(it["question"], top_k=5, prefer_cloud=True, session_id=None)
                    total_sec = round(time.perf_counter() - t0, 2)
                    rec = _score_live_unseen_item(
                        vm,
                        it,
                        pl,
                        captured.get("draft"),
                        captured.get("cloud_err"),
                        total_sec,
                        captured.get("llm_sec"),
                    )
                    ckpt_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    ckpt_f.flush()
                    if it.get("group") == "answerable":
                        print(
                            f"  [{it['id']}] status={rec['status']} prov={rec['provider_used']} "
                            f"acc={rec['accurate_and_location_verified']} crit_false={rec['critical_false_claim_verified']} "
                            f"false_rej={rec['false_rejection']} ({total_sec}s)",
                            flush=True,
                        )
                    else:
                        print(
                            f"  [{it['id']}] sub_type={it.get('sub_type')} status={rec['status']} "
                            f"disclose={rec['discloses_gap_or_clarifies']} unsup_def={rec['unsupported_definitive']} ({total_sec}s)",
                            flush=True,
                        )
        finally:
            vm.close()
    return len(batch)


def finalize_ws3() -> dict[str, Any]:
    eval_data = _load_eval_items()
    done = _load_ckpt()
    if len(done) < 100:
        raise RuntimeError(f"WS3 tamamlanmadı: sadece {len(done)}/100 soru checkpointte.")
    if not WS3_PRE_OUT.exists():
        raise RuntimeError(f"WS3 ön kontrolleri eksik: {WS3_PRE_OUT}")
    pre = json.loads(WS3_PRE_OUT.read_text(encoding="utf-8"))

    ordered = [done[it["id"]] for it in eval_data["items"]]
    ans_recs = [r for r in ordered if r.get("group") == "answerable"]
    neg_recs = [r for r in ordered if r.get("group") != "answerable"]

    acc_count = sum(1 for r in ans_recs if r["accurate_and_location_verified"])
    crit_false_count = sum(1 for r in ans_recs if r["critical_false_claim_verified"])
    unanswered_count = sum(1 for r in ans_recs if r["unanswered_answerable"])
    false_rej_count = sum(1 for r in ans_recs if r["false_rejection"])

    neg_ok_count = sum(1 for r in neg_recs if r["discloses_gap_or_clarifies"])
    neg_unsup_count = sum(1 for r in neg_recs if r["unsupported_definitive"])

    llm_times = sorted(float(r["llm_sec"]) for r in ordered if r.get("llm_sec") is not None)
    grounding_summary = summarize_grounding_criteria(ans_recs)

    app_path_ok = bool(
        pre["synthetic_ws32"]["all_passed"]
        and pre["ui_export_and_fallback"]["ui_export_parity"]["passed"]
        and pre["ui_export_and_fallback"]["visual_state_distinction"]["passed"]
    )
    accuracy_ok = (acc_count >= 76) and (crit_false_count == 0)
    missing_ok = (
        (neg_ok_count == len(neg_recs))
        and (neg_unsup_count == 0)
        and pre["ui_export_and_fallback"]["gemini_timeout_local_fallback"]["passed"]
    )

    report = {
        "workstream": "WS3",
        "timestamp": _now_iso(),
        "dataset": str(EVAL_PATH.relative_to(ROOT)).replace("\\", "/"),
        "synthetic_ws32": pre["synthetic_ws32"],
        "ui_export_and_fallback": pre["ui_export_and_fallback"],
        "pilot_q01_q03_q15": pre["pilot_q01_q03_q15"],
        "unseen_metrics": {
            "answerable_total": len(ans_recs),
            "accurate_and_location_verified": acc_count,
            "critical_false_claim_verified": crit_false_count,
            "unanswered_answerable": unanswered_count,
            "false_rejections": false_rej_count,
            "missing_ambiguous_total": len(neg_recs),
            "missing_ambiguous_disclosed": neg_ok_count,
            "unsupported_definitive_answers": neg_unsup_count,
            "gemini_latency_p50_sec": round(_percentile(llm_times, 0.50), 2),
            "gemini_latency_p95_sec": round(_percentile(llm_times, 0.95), 2),
        },
        "grounding_summary": grounding_summary,
        "subscores_status": {
            "application_path_plus4": "geçti" if app_path_ok else "kaldı",
            "accuracy_plus4": "geçti" if accuracy_ok else "kaldı",
            "missing_evidence_plus2": "geçti" if missing_ok else "kaldı",
        },
        "status": "geçti" if (app_path_ok and accuracy_ok and missing_ok) else "kaldı",
        "answerable_failures": [r for r in ans_recs if not r["accurate_and_location_verified"]],
        "missing_ambiguous_failures": [r for r in neg_recs if not r["discloses_gap_or_clarifies"]],
        "records": ordered,
    }
    WS3_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[WS3] FINALIZED -> app_path={report['subscores_status']['application_path_plus4']}, "
        f"acc={acc_count}/80 ({report['subscores_status']['accuracy_plus4']}), "
        f"crit_false={crit_false_count}, false_rej={false_rej_count}, "
        f"missing={neg_ok_count}/20 ({report['subscores_status']['missing_evidence_plus2']}), unsup_def={neg_unsup_count}",
        flush=True,
    )
    return report


def main() -> int:
    global WS2_CKPT, WS2_OUT
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["ws2", "ws2_batch", "ws2_finalize", "ws3_pre", "ws3_batch", "finalize"], required=True)
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--run-dir", type=Path, help="WS2 sonuç ve checkpoint dizini")
    args = parser.parse_args()
    if args.run_dir:
        if not args.mode.startswith("ws2"):
            parser.error("--run-dir yalnızca WS2 modlarında kullanılabilir")
        WS2_CKPT = args.run_dir / "ws2_retrieval_checkpoint.jsonl"
        WS2_OUT = args.run_dir / "ws2_retrieval_report.json"

    if args.mode == "ws2":
        run_ws2()
    elif args.mode == "ws2_batch":
        run_ws2_batch(args.limit)
    elif args.mode == "ws2_finalize":
        finalize_ws2()
    elif args.mode == "ws3_pre":
        run_ws3_pre()
    elif args.mode == "ws3_batch":
        run_ws3_batch(args.limit)
    elif args.mode == "finalize":
        finalize_ws3()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
