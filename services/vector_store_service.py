"""İstanbulzemin AI — Qdrant Vektör Veritabanı Servisi (Faz 4).

Özellikler:
- Yerel gömülü disk Qdrant (`<db_path>.qdrant`), bellek içi (`:memory:`) veya isteğe bağlı
  yerel HTTP Qdrant (`ISTANBULZEMIN_QDRANT_URL`) desteği.
- 3 Seviyeli RAPTOR hiyerarşisini tek bir birleşik veya seviye-etiketli koleksiyonda saklar:
  - Seviye 1: Belge Anlam Kartları (`document_profiles`)
  - Seviye 2: Bölüm Anlam Kartları (`section_profiles`)
  - Seviye 3: Orijinal Metin Parçaları (`chunks`)
- Aktif sürüm (`is_active=True`) ve belge silme/güncelleme temizliği ile eski sürümlerin arama
  sonuçlarına sızmasını önler.
- Aynı süreç içinde aynı dosya yolunu açan birden fazla `EngineModel` örneğinde Windows dosya
  kilidi çakışmasını önlemek için referans sayaçlı güvenli istemci paylaşımı uygular.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from qdrant_client import QdrantClient, models

_REGISTRY_LOCK = threading.RLock()
_LOCAL_CLIENT_REGISTRY: dict[str, tuple[QdrantClient, int]] = {}


def _is_safe_qdrant_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


class VectorStoreService:
    """Qdrant tabanlı 3 seviyeli vektör indeksleme ve benzerlik arama servisi."""

    def __init__(
        self,
        db_path: Path | str = ":memory:",
        qdrant_url: Optional[str] = None,
        collection_name: str = "istanbulzemin_archive",
    ) -> None:
        self.db_path = str(db_path)
        self.collection_base = collection_name
        self.collection_name = collection_name
        env_url = qdrant_url or os.environ.get("ISTANBULZEMIN_QDRANT_URL")
        self.qdrant_url = env_url.rstrip("/") if env_url else None
        self.storage_path: Optional[Path] = None
        self._shared_registry_key: Optional[str] = None
        self._client: Optional[QdrantClient] = None
        self.enabled: bool = False
        self.mode: str = "unavailable"
        self.error_detail: Optional[str] = None
        self._closed: bool = False

        self._connect()
        if self.enabled:
            self._discover_active_collection()

    def _connect(self) -> None:
        if self.qdrant_url:
            if not _is_safe_qdrant_url(self.qdrant_url):
                raise ValueError("Qdrant bağlantısı yalnızca yerel veya özel ağ adresine yapılabilir.")
            try:
                client = QdrantClient(url=self.qdrant_url, timeout=10.0)
                client.get_collections()
                self._client = client
                self.enabled = True
                self.mode = "remote"
            except Exception as exc:
                self.enabled = False
                self.mode = "unavailable"
                self.error_detail = f"Uzak Qdrant bağlantısı kurulamadı: {exc}"
            return

        if self.db_path == ":memory:":
            try:
                self._client = QdrantClient(location=":memory:")
                self.enabled = True
                self.mode = "memory"
            except Exception as exc:
                self.enabled = False
                self.mode = "unavailable"
                self.error_detail = f"Bellek içi Qdrant başlatılamadı: {exc}"
            return

        qdrant_dir = Path(self.db_path).resolve().with_suffix(".qdrant")
        qdrant_dir.mkdir(parents=True, exist_ok=True)
        self.storage_path = qdrant_dir
        key = str(qdrant_dir)

        with _REGISTRY_LOCK:
            existing = _LOCAL_CLIENT_REGISTRY.get(key)
            if existing is not None:
                client, count = existing
                _LOCAL_CLIENT_REGISTRY[key] = (client, count + 1)
                self._client = client
                self._shared_registry_key = key
                self.enabled = True
                self.mode = "embedded"
                return

            try:
                client = QdrantClient(path=key)
                _LOCAL_CLIENT_REGISTRY[key] = (client, 1)
                self._client = client
                self._shared_registry_key = key
                self.enabled = True
                self.mode = "embedded"
            except Exception as exc:
                self.enabled = False
                self.mode = "unavailable"
                self.error_detail = f"Gömülü Qdrant açılamadı: {exc}"

    def _discover_active_collection(self) -> None:
        if not self.enabled or self._client is None:
            return
        try:
            cols = [
                c.name for c in self._client.get_collections().collections
                if c.name == self.collection_base or c.name.startswith(f"{self.collection_base}_d")
            ]
            if not cols:
                return
            non_empty: list[tuple[int, str]] = []
            for name in cols:
                cnt = int(self._client.count(name, exact=True).count)
                if cnt > 0:
                    non_empty.append((cnt, name))
            if non_empty:
                # Prefer non-512 dense collections over legacy hash if both exist
                dense = [item for item in non_empty if not item[1].endswith("_d512")]
                chosen = (dense[-1] if dense else non_empty[-1])[1]
                self.collection_name = chosen
            else:
                self.collection_name = cols[-1]
        except Exception:
            pass

    @staticmethod
    def point_id(level: int, record_id: int) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"istanbulzemin:L{level}:{record_id}"))

    def collection_exists(self) -> bool:
        if not self.enabled or self._client is None:
            return False
        try:
            return bool(self._client.collection_exists(self.collection_name))
        except Exception:
            return False

    def collection_dim(self) -> Optional[int]:
        if not self.enabled or self._client is None:
            return None
        try:
            if not self._client.collection_exists(self.collection_name):
                return None
            info = self._client.get_collection(self.collection_name)
            vectors = info.config.params.vectors
            if isinstance(vectors, models.VectorParams):
                return int(vectors.size)
            return None
        except Exception:
            return None

    def total_points(self) -> int:
        if not self.enabled or self._client is None:
            return 0
        try:
            if not self._client.collection_exists(self.collection_name):
                return 0
            return int(self._client.count(self.collection_name, exact=True).count)
        except Exception:
            return 0

    def count_level_points(self, level: int, active_only: bool = True) -> int:
        if not self.enabled or self._client is None:
            return 0
        try:
            if not self._client.collection_exists(self.collection_name):
                return 0
            must = [models.FieldCondition(key="level", match=models.MatchValue(value=level))]
            if active_only:
                must.append(models.FieldCondition(key="is_active", match=models.MatchValue(value=True)))
            return int(
                self._client.count(
                    self.collection_name,
                    count_filter=models.Filter(must=must),
                    exact=True,
                ).count
            )
        except Exception:
            return 0

    def ensure_collection(self, vector_dim: int, recreate: bool = False) -> bool:
        if not self.enabled or self._client is None or vector_dim <= 0:
            return False
        try:
            target_name = f"{self.collection_base}_d{vector_dim}"
            if recreate:
                for col in self._client.get_collections().collections:
                    if col.name == self.collection_base or col.name.startswith(f"{self.collection_base}_d"):
                        self._client.delete(
                            collection_name=col.name,
                            points_selector=models.FilterSelector(filter=models.Filter()),
                        )

            if self._client.collection_exists(target_name):
                self.collection_name = target_name
                return True

            current_dim = self.collection_dim()
            if current_dim is not None and current_dim != vector_dim and self.total_points() > 0 and not recreate:
                return False

            self._client.create_collection(
                collection_name=target_name,
                vectors_config=models.VectorParams(
                    size=vector_dim,
                    distance=models.Distance.COSINE,
                ),
            )
            self.collection_name = target_name
            return True
        except Exception as exc:
            self.error_detail = f"Koleksiyon hazırlanamadı: {exc}"
            return False

    def recreate_collection(self, vector_dim: int) -> bool:
        return self.ensure_collection(vector_dim=vector_dim, recreate=True)

    def upsert_points(
        self,
        items: list[dict[str, Any]],
        recreate_on_dim_mismatch: bool = False,
        batch_size: int = 128,
    ) -> int:
        """Verilen noktaları (Seviye 1/2/3) Qdrant koleksiyonuna yazar."""
        if not self.enabled or self._client is None or not items:
            return 0

        valid_items: list[dict[str, Any]] = []
        target_dim: Optional[int] = None
        for item in items:
            vec = item.get("vector")
            if not isinstance(vec, list) or not vec:
                continue
            if target_dim is None:
                target_dim = len(vec)
            if len(vec) != target_dim:
                continue
            valid_items.append(item)

        if not valid_items or target_dim is None:
            return 0

        if not self.ensure_collection(target_dim, recreate=False):
            if recreate_on_dim_mismatch:
                if not self.ensure_collection(target_dim, recreate=True):
                    return 0
            else:
                return 0

        points: list[models.PointStruct] = []
        for item in valid_items:
            level = int(item["level"])
            record_id = int(item["record_id"])
            payload = dict(item.get("payload") or {})
            payload.update({
                "level": level,
                "record_id": record_id,
                "doc_id": int(item["doc_id"]),
                "version_id": int(item.get("version_id") or 1),
                "is_active": bool(item.get("is_active", True)),
                "embedding_dim": target_dim,
            })
            if item.get("embedding_model"):
                payload["embedding_model"] = str(item["embedding_model"])
            points.append(
                models.PointStruct(
                    id=self.point_id(level, record_id),
                    vector=[float(x) for x in item["vector"]],
                    payload=payload,
                )
            )

        written = 0
        safe_batch = max(1, batch_size)
        for start in range(0, len(points), safe_batch):
            batch = points[start:start + safe_batch]
            self._client.upsert(collection_name=self.collection_name, points=batch)
            written += len(batch)
        return written

    def delete_by_doc(self, doc_id: int) -> None:
        if not self.enabled or self._client is None or not self.collection_exists():
            return
        try:
            self._client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=int(doc_id)))]
                    )
                ),
            )
        except Exception:
            pass

    def delete_obsolete_doc_versions(self, doc_id: int, version_id: int) -> None:
        """Retain the newly written version; propagate failures for retry."""
        if not self.enabled or self._client is None or not self.collection_exists():
            return
        self._client.delete(
            collection_name=self.collection_name,
            points_selector=models.FilterSelector(filter=models.Filter(
                must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=int(doc_id)))],
                must_not=[models.FieldCondition(key="version_id", match=models.MatchValue(value=int(version_id)))],
            )),
        )

    def delete_level_records(self, level: int, record_ids: list[int]) -> None:
        if not self.enabled or self._client is None or not record_ids or not self.collection_exists():
            return
        try:
            ids = [self.point_id(level, int(rid)) for rid in record_ids]
            self._client.delete(
                collection_name=self.collection_name,
                points_selector=models.PointIdsList(points=ids),
            )
        except Exception:
            pass

    def search(
        self,
        query_vector: list[float],
        level: int,
        limit: int = 10,
        doc_ids: Optional[list[int]] = None,
        min_score: float = 0.0,
    ) -> list[dict[str, Any]]:
        if not self.enabled or self._client is None or not query_vector or limit <= 0:
            return []
        if not self.collection_exists():
            return []
        col_dim = self.collection_dim()
        if col_dim != len(query_vector):
            return []

        must: list[models.Condition] = [
            models.FieldCondition(key="level", match=models.MatchValue(value=int(level))),
            models.FieldCondition(key="is_active", match=models.MatchValue(value=True)),
        ]
        if doc_ids:
            must.append(
                models.FieldCondition(
                    key="doc_id",
                    match=models.MatchAny(any=[int(d) for d in doc_ids]),
                )
            )

        try:
            response = self._client.query_points(
                collection_name=self.collection_name,
                query=[float(x) for x in query_vector],
                query_filter=models.Filter(must=must),
                limit=limit,
                with_payload=True,
                score_threshold=min_score if min_score > 0.0 else None,
            )
        except Exception:
            return []

        hits: list[dict[str, Any]] = []
        for point in response.points:
            payload = dict(point.payload or {})
            hits.append({
                "record_id": int(payload.get("record_id", 0)),
                "doc_id": int(payload.get("doc_id", 0)),
                "version_id": int(payload.get("version_id", 0)),
                "score": float(point.score),
                "payload": payload,
            })
        return hits

    def sync_from_catalog(
        self,
        catalog: Any,
        force_recreate: bool = False,
        embedding_model_label: Optional[str] = None,
    ) -> dict[str, Any]:
        """SQLite katalogundaki aktif 3 seviye vektörleri Qdrant ile senkronize eder."""
        if not self.enabled:
            return {"synced": 0, "skipped": 0, "vector_dim": None, "enabled": False}

        candidates: list[dict[str, Any]] = []
        dim_counts: dict[int, int] = {}

        def _collect(level: int, rows: list[dict[str, Any]], id_key: str) -> None:
            for row in rows:
                raw = row.get("embedding_json")
                if not raw:
                    continue
                try:
                    vec = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(vec, list) or not vec:
                    continue
                dim = len(vec)
                dim_counts[dim] = dim_counts.get(dim, 0) + 1
                payload: dict[str, Any] = {
                    "confidentiality": row.get("confidentiality") or "internal",
                }
                if level == 1:
                    payload["analysis_state"] = row.get("analysis_state") or "draft"
                elif level == 2:
                    payload["section_id"] = row.get("section_id") or ""
                    payload["page_number"] = row.get("page_start")
                    payload["analysis_state"] = row.get("analysis_state") or "draft"
                else:
                    payload["chunk_id"] = int(row[id_key])
                    payload["page_number"] = row.get("page_number")
                    payload["section_id"] = row.get("section_id") or ""
                    payload["analysis_state"] = "indexed"

                candidates.append({
                    "level": level,
                    "record_id": int(row[id_key]),
                    "doc_id": int(row["doc_id"]),
                    "version_id": int(row.get("version_id") or 1),
                    "vector": [float(x) for x in vec],
                    "embedding_model": embedding_model_label,
                    "payload": payload,
                })

        _collect(1, catalog.get_active_document_profile_rows(), "id")
        _collect(2, catalog.get_active_section_profile_rows(), "id")
        _collect(3, catalog.get_all_indexed_chunks_with_embeddings(), "chunk_id")

        if not candidates:
            if force_recreate and self.collection_exists():
                self._client.delete(
                    collection_name=self.collection_name,
                    points_selector=models.FilterSelector(filter=models.Filter()),
                )
            return {"synced": 0, "skipped": 0, "vector_dim": self.collection_dim(), "enabled": True}

        target_dim = max(dim_counts.items(), key=lambda item: item[1])[0]
        matching = [c for c in candidates if len(c["vector"]) == target_dim]
        skipped = len(candidates) - len(matching)

        if force_recreate:
            self.recreate_collection(target_dim)

        written = self.upsert_points(matching, recreate_on_dim_mismatch=force_recreate)
        return {
            "synced": written,
            "skipped": skipped,
            "vector_dim": target_dim,
            "enabled": True,
        }

    def status(self) -> dict[str, Any]:
        col_dim = self.collection_dim()
        total = self.total_points()
        return {
            "backend": "qdrant",
            "enabled": self.enabled,
            "mode": self.mode,
            "location": str(self.storage_path) if self.storage_path else (self.qdrant_url or ":memory:"),
            "collection_name": self.collection_name,
            "vector_dim": col_dim,
            "points_count": total,
            "level_counts": {
                "level1": self.count_level_points(1) if total else 0,
                "level2": self.count_level_points(2) if total else 0,
                "level3": self.count_level_points(3) if total else 0,
            },
            "error_detail": self.error_detail,
        }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._shared_registry_key is not None:
            with _REGISTRY_LOCK:
                entry = _LOCAL_CLIENT_REGISTRY.get(self._shared_registry_key)
                if entry is not None:
                    client, count = entry
                    if count <= 1:
                        _LOCAL_CLIENT_REGISTRY.pop(self._shared_registry_key, None)
                        try:
                            client.close()
                        except Exception:
                            pass
                    else:
                        _LOCAL_CLIENT_REGISTRY[self._shared_registry_key] = (client, count - 1)
        elif self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
        self._client = None


def sync_catalog_vectors(
    catalog: Any,
    ollama: Any,
    vector_store: Optional[VectorStoreService] = None,
    reindex_all: bool = False,
    batch_size: int = 32,
    use_remote_if_available: bool = True,
    require_dense: bool = False,
) -> dict[str, Any]:
    """Eksik veya tüm aktif L1/L2/L3 kayıtları için vektör üretir, SQLite ve Qdrant'ı senkronize eder."""
    if vector_store is not None and not vector_store.enabled:
        raise RuntimeError('Qdrant erişilemiyor; vektör yenileme başlatılmadı.')
    l1_rows = catalog.get_active_document_profile_rows()
    l2_rows = catalog.get_active_section_profile_rows()
    l3_rows = catalog.get_all_indexed_chunks_with_embeddings()

    def _needs_embed(raw_emb: Any, target_dim: Optional[int]) -> bool:
        if reindex_all or not raw_emb:
            return True
        if target_dim is None:
            return False
        try:
            vec = json.loads(raw_emb)
            return not isinstance(vec, list) or len(vec) != target_dim
        except Exception:
            return True

    existing_dims = {len(json.loads(r['embedding_json'])) for r in l1_rows + l2_rows + l3_rows if r.get('embedding_json')}
    protect_dense = any(dim != ollama.vector_dim for dim in existing_dims)
    pending_writes = []
    chosen_model = None
    chosen_dim = None

    def validate_batch(rows, vectors, label):
        nonlocal chosen_model, chosen_dim
        if len(vectors) != len(rows) or not vectors:
            raise RuntimeError('Embedding çıktısı eksik; mevcut indeks korunuyor.')
        dim = len(vectors[0])
        if not dim or any(len(v) != dim for v in vectors):
            raise RuntimeError('Embedding boyutları tutarsız; mevcut indeks korunuyor.')
        if any(not math.isfinite(float(x)) for v in vectors for x in v):
            raise RuntimeError('Embedding sonlu olmayan sayı içeriyor; mevcut indeks korunuyor.')
        if (require_dense or protect_dense) and label.startswith('deterministic-hash-'):
            raise RuntimeError('Yerel embedding modeli erişilemiyor; gerçek vektörler hash yedeğiyle değiştirilmeyecek.')
        if chosen_model is not None and (chosen_model != label or chosen_dim != dim):
            raise RuntimeError('İşlem sırasında embedding modeli değişti; mevcut indeks korunuyor.')
        chosen_model, chosen_dim = label, dim

    target_dim: Optional[int] = None
    probe_model = f"deterministic-hash-{ollama.vector_dim}"
    if reindex_all or require_dense or any(not r.get('embedding_json') for r in l1_rows + l2_rows + l3_rows):
        probe_vecs, probe_model = ollama.embed_texts(
            ["istanbulzemin"], use_remote_if_available=use_remote_if_available, batch_size=1
        )
        validate_batch([None], probe_vecs, probe_model)
        if probe_vecs:
            target_dim = len(probe_vecs[0])

    l1_todo = [r for r in l1_rows if _needs_embed(r.get("embedding_json"), target_dim)]
    l2_todo = [r for r in l2_rows if _needs_embed(r.get("embedding_json"), target_dim)]
    l3_todo = [r for r in l3_rows if _needs_embed(r.get("embedding_json"), target_dim)]

    updated = {"level1": 0, "level2": 0, "level3": 0}
    model_used = probe_model

    if l1_todo:
        texts = [
            (
                f"{r.get('subject') or ''} {r.get('purpose') or ''} {r.get('scope') or ''} "
                f"{r.get('overall_summary') or ''} "
                f"{' '.join(str(x) for x in json.loads(r.get('key_entities_json') or '[]'))} "
                f"{' '.join(str(x) for x in json.loads(r.get('related_project_codes_json') or '[]'))}"
            ).strip()[:2000]
            for r in l1_todo
        ]
        vecs, model_used = ollama.embed_texts(
            texts, use_remote_if_available=use_remote_if_available, batch_size=batch_size
        )
        pairs = [(int(r["id"]), vec) for r, vec in zip(l1_todo, vecs)]
        validate_batch(l1_todo, vecs, model_used)
        pending_writes.append(("level1", "document_profiles", pairs))

    if l2_todo:
        texts = [
            (
                f"{r.get('section_title') or ''} {r.get('section_path') or ''} {r.get('summary') or ''} "
                f"{' '.join(str(x) for x in json.loads(r.get('key_concepts_json') or '[]'))} "
                f"{' '.join(str(x) for x in json.loads(r.get('key_amounts_json') or '[]'))} "
                f"{' '.join(str(x) for x in json.loads(r.get('key_dates_json') or '[]'))}"
            ).strip()[:1500]
            for r in l2_todo
        ]
        vecs, model_used = ollama.embed_texts(
            texts, use_remote_if_available=use_remote_if_available, batch_size=batch_size
        )
        pairs = [(int(r["id"]), vec) for r, vec in zip(l2_todo, vecs)]
        validate_batch(l2_todo, vecs, model_used)
        pending_writes.append(("level2", "section_profiles", pairs))

    if l3_todo:
        texts = [str(r.get("text") or "") for r in l3_todo]
        vecs, model_used = ollama.embed_texts(
            texts, use_remote_if_available=use_remote_if_available, batch_size=batch_size
        )
        pairs = [(int(r["chunk_id"]), vec) for r, vec in zip(l3_todo, vecs)]
        validate_batch(l3_todo, vecs, model_used)
        pending_writes.append(("level3", "chunks", pairs))

    with catalog.atomic():
        for level, table, pairs in pending_writes:
            updated[level] = catalog.update_embeddings_batch(table, pairs)

    qdrant_sync = {"synced": 0, "skipped": 0, "vector_dim": None, "enabled": False}
    if vector_store is not None and vector_store.enabled:
        qdrant_sync = vector_store.sync_from_catalog(
            catalog,
            force_recreate=reindex_all,
            embedding_model_label=model_used if (l1_todo or l2_todo or l3_todo) else None,
        )
        expected = len(l1_rows) + len(l2_rows) + len(l3_rows)
        if qdrant_sync['synced'] != expected or qdrant_sync['skipped']:
            raise RuntimeError('Qdrant senkronizasyonu eksik; SQLite vektörleri korunuyor, indeks yeniden kurulmalı.')

    return {
        "updated": updated,
        "total_active": {"level1": len(l1_rows), "level2": len(l2_rows), "level3": len(l3_rows)},
        "embedding_model": model_used,
        "qdrant": qdrant_sync,
    }

