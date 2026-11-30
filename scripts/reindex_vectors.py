"""İstanbulzemin AI — Faz 4 Kontrollü Vektör Yeniden İndeksleme Aracı."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.catalog_model import CatalogModel
from models.ollama_model import OllamaModel
from models.settings_model import resolve_runtime_profile
from services.vector_store_service import VectorStoreService, sync_catalog_vectors


def _write_output(output_path: Path | None, rendered: str) -> None:
    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="SQLite katalogundaki L1/L2/L3 kayıtlarını kontrollü profille vektörler."
    )
    parser.add_argument("--profile", type=str, default=None, help="Ortak profil adı (embedding-profile.json)")
    parser.add_argument("--source-db", type=Path, default=None, help="Aday kopya hazırlanacak kaynak SQLite kataloğu")
    parser.add_argument("--prepare-candidate", action="store_true", help="Kaynak katalogdan WAL-uyumlu aday kopya oluştur")
    parser.add_argument("--overwrite", action="store_true", help="Var olan aday veritabanının üzerine yaz (--prepare-candidate ile)")
    parser.add_argument("--database", type=Path, default=None, help="Hedef SQLite katalog dosyası")
    parser.add_argument("--qdrant-path", type=Path, default=None, help="Hedef gömülü Qdrant dizini")
    parser.add_argument("--collection-name", type=str, default=None, help="Hedef Qdrant koleksiyon adı")
    parser.add_argument("--embedding-model", type=str, default=None, help="Yerel Ollama embedding modeli")
    parser.add_argument("--batch-size", type=int, default=32, help="Toplu vektörleştirme grup boyutu")
    parser.add_argument("--page-size", type=int, default=256, help="Anahtar kümeli (keyset) sayfa boyutu")
    parser.add_argument("--reindex-all", action="store_true", help="Mevcut tüm kayıtları yeniden vektörle")
    parser.add_argument("--resume", action="store_true", help="Son eksik gruptan devam et (aday koleksiyonu silmez)")
    parser.add_argument("--stop-after-batches", type=int, default=None, help="Test/denetim için N grup sonrası durdur")
    parser.add_argument("--allow-hash-fallback", action="store_true", help="Model kapalıysa deterministik hash yedeğine izin ver")
    parser.add_argument("--check", action="store_true", help="Yerel embedding modelini ve küçük /api/embed isteğini doğrula")
    parser.add_argument("--output", type=Path, default=None, help="Sonucu JSON dosyasına yaz")
    args = parser.parse_args()

    if args.batch_size < 1:
        parser.error("--batch-size pozitif olmalıdır")
    if args.page_size < 1:
        parser.error("--page-size pozitif olmalıdır")
    if args.prepare_candidate and args.resume:
        parser.error(
            "--prepare-candidate ve --resume aynı komutta kullanılamaz: "
            "ilk aday oluşturma için '--prepare-candidate --source-db <kaynak.db>', "
            "mevcut adayda kaldığı yerden devam için yalnızca '--resume' kullanın."
        )
    if args.source_db and not args.prepare_candidate:
        parser.error(
            "--source-db yalnızca --prepare-candidate ile ilk aday oluşturmada kullanılır; "
            "mevcut adayda devam etmek için --source-db vermeden --resume kullanın."
        )
    if args.overwrite and not args.prepare_candidate:
        parser.error("--overwrite yalnızca --prepare-candidate ile birlikte kullanılabilir.")

    try:
        prof = resolve_runtime_profile(
            profile_name=args.profile,
            db_path=args.database,
            qdrant_path=args.qdrant_path,
            collection_name=args.collection_name,
            embedding_model=args.embedding_model,
        )
    except ValueError as exc:
        parser.error(str(exc))

    target_db = Path(prof["db_path"]).resolve()
    target_qdrant = Path(prof["qdrant_path"]).resolve()
    collection_name = str(prof["collection_name"])
    model_name = str(prof["embedding_model"])
    expected_digest = prof.get("model_digest")

    ollama = OllamaModel(embedding_model=model_name, expected_model_digest=expected_digest)
    if args.check:
        probe = ollama.probe_embedding_profile()
        result: dict[str, Any] = {
            "profile": {
                "profile_name": prof["profile_name"],
                "embedding_model": model_name,
                "expected_model_digest": expected_digest,
                "collection_name": collection_name,
                "target_db": str(target_db),
                "target_qdrant": str(target_qdrant),
            },
            "embedding_readiness": probe,
        }
        rendered = json.dumps(result, ensure_ascii=False, indent=2)
        print(rendered)
        _write_output(args.output, rendered)
        return 0 if (probe.get("ready") and probe.get("probe_ok")) else 1

    readiness = ollama.embedding_readiness()
    result: dict[str, Any] = {
        "profile": {
            "profile_name": prof["profile_name"],
            "source_db": str(args.source_db.resolve()) if args.source_db else None,
            "target_db": str(target_db),
            "target_qdrant": str(target_qdrant),
            "collection_name": collection_name,
            "embedding_model": model_name,
            "expected_model_digest": expected_digest,
            "resume": bool(args.resume),
            "reindex_all": bool(args.reindex_all),
        },
        "embedding_readiness": readiness,
    }

    if args.prepare_candidate:
        if not args.source_db:
            parser.error("--prepare-candidate için --source-db gereklidir")
        clone_info = CatalogModel.clone_sqlite_candidate(
            args.source_db,
            target_db,
            overwrite=bool(args.overwrite),
        )
        result["candidate_clone"] = clone_info
        lvls = clone_info.get("levels") or {}
        print(
            f"[Aday Klon] kaynak={clone_info['source_db']} -> hedef={clone_info['target_db']} "
            f"(L1={lvls.get('level1', {}).get('active_rows')}, "
            f"L2={lvls.get('level2', {}).get('active_rows')}, "
            f"L3={lvls.get('level3', {}).get('active_rows')})",
            file=sys.stderr,
            flush=True,
        )

    if not target_db.is_file():
        parser.error(f"Hedef --database dosyası bulunamadı: {target_db}")

    is_eg2 = OllamaModel.is_embeddinggemma2_model(model_name)
    require_dense = (not args.allow_hash_fallback) or is_eg2
    if not readiness["ready"] and require_dense:
        result["error"] = readiness.get("message") or "Yerel embedding modeli hazır değil."
        rendered = json.dumps(result, ensure_ascii=False, indent=2)
        print(rendered)
        _write_output(args.output, rendered)
        return 1

    print(
        f"[Baslangic] profil={prof['profile_name']} | kaynak_db={args.source_db or '(yok)'} | "
        f"hedef_db={target_db} | qdrant={target_qdrant} ({collection_name}) | "
        f"model={model_name} | digest={readiness.get('model_digest')} | "
        f"query_format={readiness.get('query_format')} | document_format={readiness.get('document_format')} | "
        f"resume={bool(args.resume)}",
        file=sys.stderr,
        flush=True,
    )

    t0 = time.perf_counter()
    catalog = CatalogModel(target_db)
    vector_store = VectorStoreService(
        db_path=target_db,
        qdrant_path=target_qdrant,
        collection_name=collection_name,
        embedding_model=model_name,
        expected_model_digest=expected_digest,
    )
    exit_code = 1
    try:
        def _progress(lvl: int, done: int, total: int) -> None:
            if done == total or done % max(args.batch_size * 5, 160) == 0:
                elapsed = max(0.001, time.perf_counter() - t0)
                print(
                    f"[Ilerleme] L{lvl} {done}/{total} ({elapsed:.1f}s)",
                    file=sys.stderr,
                    flush=True,
                )

        sync_report = sync_catalog_vectors(
            catalog=catalog,
            ollama=ollama,
            vector_store=vector_store,
            reindex_all=args.reindex_all,
            batch_size=args.batch_size,
            use_remote_if_available=bool(readiness["ready"]),
            require_dense=require_dense,
            resume=args.resume,
            checkpoint_per_batch=True,
            page_size=args.page_size,
            model_digest=readiness.get("model_digest"),
            stop_after_batches=args.stop_after_batches,
            progress_callback=_progress,
        )
        duration = round(time.perf_counter() - t0, 3)
        raw_updated = sync_report.get("run_updated_records")
        run_updated = (
            int(raw_updated)
            if raw_updated is not None
            else sum(int(v) for v in (sync_report.get("updated") or {}).values())
        )
        run_rps = round(run_updated / max(0.001, duration), 2) if run_updated > 0 else 0.0
        result["duration_sec"] = duration
        result["run_updated_records"] = run_updated
        result["run_records_per_sec"] = run_rps
        result["records_per_sec"] = run_rps
        result["job_totals"] = sync_report.get("job_totals")
        result["sync"] = sync_report
        result["vector_store"] = vector_store.status()
        parity = sync_report.get("parity") or {}
        parity_all_ok = all(bool(v.get("parity_ok")) for v in parity.values()) if parity else True
        exit_code = 0 if parity_all_ok else 1
    except InterruptedError as exc:
        result["interrupted"] = True
        result["error"] = str(exc)
        result["duration_sec"] = round(time.perf_counter() - t0, 3)
        result["vector_store"] = vector_store.status()
        exit_code = 2
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["duration_sec"] = round(time.perf_counter() - t0, 3)
        exit_code = 1
    finally:
        vector_store.close()
        catalog.close()

    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    print(rendered)
    _write_output(args.output, rendered)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

