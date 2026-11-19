"""İstanbulzemin AI — Faz 4 Toplu Vektör Yeniden İndeksleme Aracı (EmbeddingGemma + Qdrant)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.catalog_model import CatalogModel
from models.ollama_model import OllamaModel
from services.vector_store_service import VectorStoreService, sync_catalog_vectors


def main() -> int:
    parser = argparse.ArgumentParser(
        description="SQLite katalogundaki L1/L2/L3 kayıtlarını EmbeddingGemma ve Qdrant ile vektörler."
    )
    parser.add_argument("--database", type=Path, help="Hedef SQLite katalog dosyası")
    parser.add_argument("--embedding-model", default="embeddinggemma", help="Yerel Ollama embedding modeli")
    parser.add_argument("--batch-size", type=int, default=32, help="Toplu vektörleştirme grup boyutu")
    parser.add_argument("--reindex-all", action="store_true", help="Mevcut tüm kayıtları yeniden vektörle")
    parser.add_argument("--allow-hash-fallback", action="store_true", help="Model kapalıysa deterministik hash yedeğine izin ver")
    parser.add_argument("--check", action="store_true", help="Sadece yerel embedding modeli hazırlığını denetle")
    parser.add_argument("--output", type=Path, help="Sonucu JSON dosyasına yaz")
    args = parser.parse_args()

    if args.batch_size < 1:
        parser.error("--batch-size pozitif olmalıdır")

    ollama = OllamaModel(embedding_model=args.embedding_model)
    readiness = ollama.embedding_readiness()
    result: dict = {"embedding_readiness": readiness}

    if not args.check:
        if not args.database or not args.database.is_file():
            parser.error("Mevcut bir --database dosyası gereklidir")
        if not readiness["ready"] and not args.allow_hash_fallback:
            rendered = json.dumps(result, ensure_ascii=False, indent=2)
            print(rendered)
            return 1

        t0 = time.perf_counter()
        catalog = CatalogModel(args.database)
        vector_store = VectorStoreService(db_path=args.database)
        try:
            sync_report = sync_catalog_vectors(
                catalog=catalog,
                ollama=ollama,
                vector_store=vector_store,
                reindex_all=args.reindex_all,
                batch_size=args.batch_size,
                use_remote_if_available=readiness["ready"],
                require_dense=not args.allow_hash_fallback,
            )
            result["duration_sec"] = round(time.perf_counter() - t0, 3)
            result["sync"] = sync_report
            result["vector_store"] = vector_store.status()
        finally:
            vector_store.close()
            catalog.close()

    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")

    return 0 if (args.check and readiness["ready"]) or (not args.check and "sync" in result) else 1


if __name__ == "__main__":
    sys.exit(main())
