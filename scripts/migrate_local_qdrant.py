"""Copy a trusted Qdrant Python local store to a disk-backed Qdrant service."""

from __future__ import annotations

import argparse
from contextlib import closing
import io
import json
from pathlib import Path
import pickle
import sqlite3

from qdrant_client import QdrantClient, models


class LocalPointReader(pickle.Unpickler):
    def find_class(self, module: str, name: str):
        if module == models.PointStruct.__module__ and name == "PointStruct":
            return models.PointStruct
        raise pickle.UnpicklingError(f"Unexpected global in Qdrant local point: {module}.{name}")


def source_state(db: sqlite3.Connection) -> tuple[int, int]:
    count, last_id = db.execute("SELECT count(*), coalesce(max(rowid), 0) FROM points").fetchone()
    return count, last_id


def copy_collection(
    source: Path, client: QdrantClient, name: str, config: models.CreateCollection, batch_size: int
) -> None:
    vectors = config.vectors
    if not isinstance(vectors, models.VectorParams) or config.sparse_vectors:
        raise ValueError(f"{name} does not use a single dense vector")
    vectors = vectors.model_copy(update={"on_disk": True})
    if not client.collection_exists(name):
        client.create_collection(
            collection_name=name,
            vectors_config=vectors,
            on_disk_payload=True,
            optimizers_config=models.OptimizersConfigDiff(indexing_threshold=0, max_optimization_threads=1),
        )
    target_vectors = client.get_collection(name).config.params.vectors
    if (
        not isinstance(target_vectors, models.VectorParams)
        or target_vectors.size != vectors.size
        or target_vectors.distance != vectors.distance
        or not (target_vectors.on_disk is True or target_vectors.memory == "cold")
    ):
        raise RuntimeError(f"Target collection {name} has different vector settings")

    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        expected = source_state(db)
        previous_mtime = source.stat().st_mtime_ns
        print(f"{name}: copying {expected[0]} points", flush=True)
        cursor = copied = 0
        while True:
            rows = db.execute(
                "SELECT rowid, point FROM points WHERE rowid > ? AND rowid <= ? ORDER BY rowid LIMIT ?",
                (cursor, expected[1], batch_size),
            ).fetchall()
            if not rows:
                break
            points = [LocalPointReader(io.BytesIO(blob)).load() for _, blob in rows]
            client.upsert(name, points, wait=True)
            cursor = rows[-1][0]
            copied += len(points)
            if copied == expected[0] or copied % (batch_size * 40) == 0:
                print(f"{name}: {copied}/{expected[0]}", flush=True)
        if source_state(db) != expected or source.stat().st_mtime_ns != previous_mtime:
            raise RuntimeError(f"Source collection changed during the copy: {name}")
    if copied != expected[0] or client.count(name, exact=True).count != expected[0]:
        raise RuntimeError(f"Point count mismatch for {name}")
    client.update_collection(
        name, optimizers_config=models.OptimizersConfigDiff(indexing_threshold=20000, max_optimization_threads=1)
    )
    print(f"{name}: verified {copied} points; search index optimization enabled", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--url", default="http://127.0.0.1:6333", choices=["http://127.0.0.1:6333"])
    parser.add_argument("--batch-size", type=int, default=256)
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 512:
        parser.error("--batch-size must be between 1 and 512")
    source = args.source.resolve(strict=True)
    meta = json.loads((source / "meta.json").read_text(encoding="utf-8"))
    if not meta.get("collections"):
        raise RuntimeError("Source contains no collections")
    client = QdrantClient(url=args.url, prefer_grpc=True, timeout=60)
    try:
        for name, data in meta["collections"].items():
            path = (source / "collection" / name / "storage.sqlite").resolve(strict=True)
            if not path.is_relative_to(source / "collection"):
                raise ValueError(f"Invalid collection name: {name}")
            copy_collection(path, client, name, models.CreateCollection.model_validate(data), args.batch_size)
        existing_aliases = {item.alias_name: item.collection_name for item in client.get_aliases().aliases}
        for alias, collection in meta.get("aliases", {}).items():
            if alias in existing_aliases:
                if existing_aliases[alias] != collection:
                    raise RuntimeError(f"Alias points to another collection: {alias}")
                continue
            client.update_collection_aliases([
                models.CreateAliasOperation(create_alias=models.CreateAlias(collection_name=collection, alias_name=alias))
            ])
    finally:
        client.close()


if __name__ == "__main__":
    main()
