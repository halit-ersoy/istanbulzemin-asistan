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
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urlparse

from qdrant_client import QdrantClient, models

from models.ollama_model import OllamaModel, OperationPausedError

_REGISTRY_LOCK = threading.RLock()
_LOCAL_CLIENT_REGISTRY: dict[str, tuple[QdrantClient, int, threading.RLock]] = {}
_CLIENT_WRITE_GEN: dict[int, int] = {}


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
        qdrant_path: Optional[Path | str] = None,
        embedding_model: Optional[str] = None,
        expected_model_digest: Optional[str] = None,
        defer_connect: bool = False,
        on_ready_callback: Optional[Callable[[], None]] = None,
    ) -> None:
        self.db_path = str(db_path)
        self.collection_base = str(collection_name or "istanbulzemin_archive").strip() or "istanbulzemin_archive"
        self.collection_name = self.collection_base
        self.expected_embedding_model: Optional[str] = (
            str(embedding_model).strip() if embedding_model and str(embedding_model).strip() else None
        )
        self.expected_model_digest: Optional[str] = (
            str(expected_model_digest).strip() if expected_model_digest and str(expected_model_digest).strip() else None
        )
        env_url = qdrant_url or os.environ.get("ISTANBULZEMIN_QDRANT_URL")
        self.qdrant_url = env_url.rstrip("/") if env_url else None
        self.storage_path: Optional[Path] = Path(qdrant_path).resolve() if qdrant_path else None
        self._shared_registry_key: Optional[str] = None
        self._client: Optional[QdrantClient] = None
        self._client_lock: threading.RLock = threading.RLock()
        self._ready_event: threading.Event = threading.Event()
        self._connecting: bool = False
        self._on_ready_callback = on_ready_callback
        self.enabled: bool = False
        self.mode: str = "unavailable"
        self.error_detail: Optional[str] = None
        self._closed: bool = False
        self._collection_meta: dict[str, dict[str, Any]] = {}
        self._cache_gen: int = -1
        self._cached_total_points: dict[str, int] = {}
        self._cached_level_counts: dict[tuple[str, int, bool], int] = {}
        self._cached_col_dim: dict[str, Optional[int]] = {}

        if defer_connect and not self.qdrant_url and (self.db_path != ":memory:" or self.storage_path is not None):
            self._connecting = True
            self.mode = "warming_up"
            threading.Thread(
                target=self._background_connect,
                name="istanbulzemin-qdrant-warmup",
                daemon=True,
            ).start()
        else:
            self._connect()
            if self.enabled:
                self._load_collection_metadata()
                self._discover_active_collection()
            self._ready_event.set()

    def _background_connect(self) -> None:
        try:
            self._connect()
            if self.enabled:
                self._load_collection_metadata()
                self._discover_active_collection()
        finally:
            self._connecting = False
            self._ready_event.set()
        cb = self._on_ready_callback
        if cb is not None and self.enabled and not self._closed:
            try:
                cb()
            except Exception:
                pass

    def _wait_ready(self, timeout: Optional[float] = 60.0) -> bool:
        if self._ready_event.is_set():
            return True
        return self._ready_event.wait(timeout=timeout)

    def is_warming_up(self) -> bool:
        return bool(self._connecting and not self._ready_event.is_set())

    def ensure_ready(self, timeout: Optional[float] = 60.0) -> bool:
        if not self._ready_event.is_set():
            self._wait_ready(timeout=timeout)
        return bool(self.enabled)

    def _sync_cache_gen(self) -> None:
        if self._client is None:
            return
        cur_gen = _CLIENT_WRITE_GEN.get(id(self._client), 0)
        if self._cache_gen != cur_gen:
            self._cached_total_points.clear()
            self._cached_level_counts.clear()
            self._cached_col_dim.clear()
            self._cache_gen = cur_gen

    def _invalidate_count_cache(self, *, clear_dim: bool = False) -> None:
        self._cached_total_points.clear()
        self._cached_level_counts.clear()
        if clear_dim:
            self._cached_col_dim.clear()
        if self._client is not None:
            cid = id(self._client)
            new_gen = _CLIENT_WRITE_GEN.get(cid, 0) + 1
            _CLIENT_WRITE_GEN[cid] = new_gen
            self._cache_gen = new_gen

    def _metadata_file(self) -> Optional[Path]:
        if self.storage_path is None:
            return None
        return self.storage_path / "collection_metadata.json"

    def _load_collection_metadata(self) -> None:
        meta_file = self._metadata_file()
        if meta_file and meta_file.is_file():
            try:
                loaded = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._collection_meta = loaded
            except Exception:
                self._collection_meta = {}

    def _save_collection_metadata(self, col_name: str, meta: dict[str, Any]) -> None:
        existing = dict(self._collection_meta.get(col_name) or {})
        for k, v in meta.items():
            if v is not None:
                existing[k] = v
        self._collection_meta[col_name] = existing
        meta_file = self._metadata_file()
        if meta_file:
            meta_file.parent.mkdir(parents=True, exist_ok=True)
            meta_file.write_text(
                json.dumps(self._collection_meta, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    def _connect(self) -> None:
        if self.qdrant_url:
            if not _is_safe_qdrant_url(self.qdrant_url):
                raise ValueError("Qdrant bağlantısı yalnızca yerel veya özel ağ adresine yapılabilir.")
            try:
                client = QdrantClient(url=self.qdrant_url, timeout=10)
                client.get_collections()
                self._client = client
                self._client_lock = threading.RLock()
                self.enabled = True
                self.mode = "remote"
            except Exception as exc:
                self.enabled = False
                self.mode = "unavailable"
                self.error_detail = f"Uzak Qdrant bağlantısı kurulamadı: {exc}"
            return

        if self.db_path == ":memory:" and self.storage_path is None:
            try:
                self._client = QdrantClient(location=":memory:")
                self._client_lock = threading.RLock()
                self.enabled = True
                self.mode = "memory"
            except Exception as exc:
                self.enabled = False
                self.mode = "unavailable"
                self.error_detail = f"Bellek içi Qdrant başlatılamadı: {exc}"
            return

        qdrant_dir = self.storage_path or Path(self.db_path).resolve().with_suffix(".qdrant")
        qdrant_dir.mkdir(parents=True, exist_ok=True)
        self.storage_path = qdrant_dir
        key = str(qdrant_dir)

        with _REGISTRY_LOCK:
            existing = _LOCAL_CLIENT_REGISTRY.get(key)
            if existing is not None:
                client, count, lock = existing
                _LOCAL_CLIENT_REGISTRY[key] = (client, count + 1, lock)
                self._client = client
                self._client_lock = lock
                self._shared_registry_key = key
                self.enabled = True
                self.mode = "embedded"
                return

            try:
                client = QdrantClient(path=key)
                lock = threading.RLock()
                _LOCAL_CLIENT_REGISTRY[key] = (client, 1, lock)
                self._client = client
                self._client_lock = lock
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
            with self._client_lock:
                cols = [
                    c.name for c in self._client.get_collections().collections
                    if c.name == self.collection_base or c.name.startswith(f"{self.collection_base}_d")
                ]
                if not cols:
                    return
                if self.expected_embedding_model:
                    for name in cols:
                        meta_mdl = (self._collection_meta.get(name) or {}).get("embedding_model")
                        if meta_mdl and OllamaModel.embedding_models_match(meta_mdl, self.expected_embedding_model):
                            self.collection_name = name
                            return
                non_empty: list[tuple[int, str]] = []
                for name in cols:
                    try:
                        info = self._client.get_collection(name)
                        pts_cnt = getattr(info, "points_count", None)
                        cnt = int(pts_cnt) if pts_cnt is not None else int(self._client.count(name, exact=True).count)
                    except Exception:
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
    def point_id(level: int, record_id: int, version_id: Optional[int] = None) -> str:
        if version_id is not None:
            return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"istanbulzemin:L{level}:{record_id}:v{int(version_id)}"))
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"istanbulzemin:L{level}:{record_id}"))

    def collection_exists(self) -> bool:
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None:
            return False
        try:
            with self._client_lock:
                return bool(self._client.collection_exists(self.collection_name))
        except Exception:
            return False

    def collection_dim(self) -> Optional[int]:
        if not self._ready_event.is_set() and self._connecting:
            return None
        if not self.enabled or self._client is None:
            return None
        try:
            with self._client_lock:
                self._sync_cache_gen()
                col = self.collection_name
                if col in self._cached_col_dim:
                    return self._cached_col_dim[col]
                if not self._client.collection_exists(col):
                    return None
                info = self._client.get_collection(col)
                vectors = info.config.params.vectors
                if isinstance(vectors, models.VectorParams):
                    dim = int(vectors.size)
                    self._cached_col_dim[col] = dim
                    return dim
                return None
        except Exception:
            return None

    def collection_embedding_model(self, collection_name: Optional[str] = None) -> Optional[str]:
        col = collection_name or self.collection_name
        meta = self._collection_meta.get(col) or {}
        if meta.get("embedding_model"):
            return str(meta["embedding_model"])
        if not self._ready_event.is_set() and self._connecting:
            return None
        if not self.enabled or self._client is None:
            return None
        try:
            with self._client_lock:
                if not self._client.collection_exists(col):
                    return None
                points, _ = self._client.scroll(
                    collection_name=col,
                    limit=5,
                    with_payload=True,
                    with_vectors=False,
                )
                found_models = {
                    str(pt.payload.get("embedding_model")).strip()
                    for pt in (points or [])
                    if getattr(pt, "payload", None)
                    and pt.payload.get("embedding_model")
                    and str(pt.payload.get("embedding_model")).strip() != "stored"
                }
                if len(found_models) == 1:
                    mdl = next(iter(found_models))
                    self._collection_meta.setdefault(col, {})["embedding_model"] = mdl
                    return mdl
                if len(found_models) > 1:
                    return f"mixed:{','.join(sorted(found_models))}"
        except Exception:
            return None
        return None

    def collection_model_digest(self, collection_name: Optional[str] = None) -> Optional[str]:
        col = collection_name or self.collection_name
        meta = self._collection_meta.get(col) or {}
        raw = meta.get("model_digest")
        return str(raw).strip() if raw and str(raw).strip() else None

    def collection_metadata(self, collection_name: Optional[str] = None) -> dict[str, Any]:
        col = collection_name or self.collection_name
        meta = dict(self._collection_meta.get(col) or {})
        if not meta.get("embedding_model"):
            inferred = self.collection_embedding_model(col)
            if inferred:
                meta["embedding_model"] = inferred
        if not meta.get("vector_dim") and col == self.collection_name:
            meta["vector_dim"] = self.collection_dim()
        return meta

    def validate_model_compatibility(
        self,
        incoming_model: Optional[str],
        vector_dim: int,
        require_dense: bool = False,
        allow_recreate: bool = False,
        incoming_digest: Optional[str] = None,
        catalog_digest: Optional[str] = None,
    ) -> None:
        """Aynı boyuttaki farklı modeller ve aynı model etiketi altındaki farklı ağırlık özetleri (digest) dahil model uyumsuzluğunu veya hash kaçağını durdurur."""
        if not self._ready_event.is_set():
            self._wait_ready()
        clean_in = str(incoming_model).strip() if incoming_model else None
        if clean_in == "stored":
            clean_in = None

        is_hash_in = bool(clean_in and clean_in.startswith("deterministic-hash-"))
        expected_is_eg2 = bool(
            self.expected_embedding_model
            and OllamaModel.is_embeddinggemma2_model(self.expected_embedding_model)
        )
        active_bound = None
        if self.enabled and self._client is not None and self.total_points() > 0:
            active_bound = self.collection_embedding_model(self.collection_name)

        if is_hash_in:
            if (
                require_dense
                or expected_is_eg2
                or (
                    not allow_recreate
                    and active_bound
                    and not str(active_bound).startswith("deterministic-hash-")
                )
            ):
                raise RuntimeError(
                    f"Aday/yoğun dizin için deterministik hash vektörü kabul edilmez (gelen={clean_in})."
                )

        target_name = self._target_collection_name(vector_dim)
        bound_in_meta = (self._collection_meta.get(target_name) or {}).get("embedding_model")
        allow_legacy_recreate = bool(
            (
                allow_recreate
                or (
                    bound_in_meta
                    and clean_in
                    and OllamaModel.embedding_models_match(bound_in_meta, clean_in)
                    and self.total_points() == 0
                )
            )
            and not require_dense
            and not expected_is_eg2
            and self.expected_embedding_model == "embeddinggemma"
        )
        if self.expected_embedding_model and clean_in and not is_hash_in and not allow_legacy_recreate:
            if not OllamaModel.embedding_models_match(self.expected_embedding_model, clean_in):
                raise RuntimeError(
                    f"Hedef profil modeli uyuşmuyor: beklenen='{self.expected_embedding_model}', gelen='{clean_in}'. Yazma durduruldu."
                )

        clean_in_digest = str(incoming_digest).strip() if incoming_digest and str(incoming_digest).strip() else None
        clean_cat_digest = str(catalog_digest).strip() if catalog_digest and str(catalog_digest).strip() else None
        clean_exp_digest = (
            str(self.expected_model_digest).strip()
            if self.expected_model_digest and str(self.expected_model_digest).strip()
            else None
        )

        # Profilde beklenen digest ile canlı model digest kontrolü (koleksiyon yeniden oluşturulsa bile geçerlidir)
        if not is_hash_in:
            if clean_exp_digest and clean_in_digest and clean_exp_digest != clean_in_digest:
                raise RuntimeError(
                    f"Model ağırlık özeti (digest) profil beklentisiyle uyuşmuyor: "
                    f"beklenen_profil_digest='{clean_exp_digest}', canlı_model_digest='{clean_in_digest}'. Yazma durduruldu."
                )
            if not allow_recreate and clean_cat_digest and clean_in_digest and clean_cat_digest != clean_in_digest:
                raise RuntimeError(
                    f"Model ağırlık özeti (digest) SQLite katalog kaydıyla uyuşmuyor: "
                    f"katalog_digest='{clean_cat_digest}', canlı_model_digest='{clean_in_digest}'. Yazma durduruldu."
                )
            if not allow_recreate and clean_exp_digest and clean_cat_digest and clean_exp_digest != clean_cat_digest:
                raise RuntimeError(
                    f"Model ağırlık özeti (digest) profil ve SQLite katalog arasında uyuşmuyor: "
                    f"beklenen_profil_digest='{clean_exp_digest}', katalog_digest='{clean_cat_digest}'. Yazma durduruldu."
                )

        if allow_recreate or not self.enabled or self._client is None:
            return

        target_name = self._target_collection_name(vector_dim)
        with self._client_lock:
            if not self._client.collection_exists(target_name):
                return
            try:
                t_info = self._client.get_collection(target_name)
                pts_c = getattr(t_info, "points_count", None)
                existing_count = int(pts_c) if pts_c is not None else int(self._client.count(target_name, exact=True).count)
            except Exception:
                existing_count = int(self._client.count(target_name, exact=True).count)
            if existing_count <= 0:
                return

            bound_model = self.collection_embedding_model(target_name)
            if bound_model and clean_in:
                if not OllamaModel.embedding_models_match(bound_model, clean_in):
                    raise RuntimeError(
                        f"Qdrant koleksiyonu ({target_name}, boyut={vector_dim}) '{bound_model}' modeline bağlı; "
                        f"'{clean_in}' vektörleri yazılamaz."
                    )
            elif bound_model is None and clean_in and OllamaModel.is_embeddinggemma2_model(clean_in):
                raise RuntimeError(
                    f"Etiketsiz mevcut Qdrant koleksiyonuna ({target_name}, boyut={vector_dim}) "
                    f"'{clean_in}' vektörleri yazılamaz; ayrı aday koleksiyon kullanın."
                )

            bound_digest = self.collection_model_digest(target_name)
            if bound_digest and not is_hash_in:
                if clean_in_digest and bound_digest != clean_in_digest:
                    raise RuntimeError(
                        f"Qdrant koleksiyonu ({target_name}) model ağırlık özeti (digest) uyuşmuyor: "
                        f"indeks_digest='{bound_digest}', canlı_model_digest='{clean_in_digest}'. Yazma durduruldu."
                    )
                if clean_exp_digest and bound_digest != clean_exp_digest:
                    raise RuntimeError(
                        f"Qdrant koleksiyonu ({target_name}) model ağırlık özeti (digest) profille uyuşmuyor: "
                        f"indeks_digest='{bound_digest}', beklenen_profil_digest='{clean_exp_digest}'. Yazma durduruldu."
                    )
                if clean_cat_digest and bound_digest != clean_cat_digest:
                    raise RuntimeError(
                        f"Qdrant koleksiyonu ({target_name}) ve SQLite katalog model ağırlık özeti (digest) uyuşmuyor: "
                        f"qdrant_digest='{bound_digest}', katalog_digest='{clean_cat_digest}'. Yazma durduruldu."
                    )

    def _target_collection_name(self, vector_dim: int) -> str:
        if self.collection_base.endswith(f"_d{vector_dim}"):
            return self.collection_base
        return f"{self.collection_base}_d{vector_dim}"

    def target_collection_for_dim(self, vector_dim: Optional[int] = None) -> str:
        if vector_dim is not None and int(vector_dim) > 0:
            return self._target_collection_name(int(vector_dim))
        return self.collection_name

    def total_points(self, *, exact: bool = False) -> int:
        if not self._ready_event.is_set() and self._connecting:
            return 0
        if not self.enabled or self._client is None:
            return 0
        try:
            with self._client_lock:
                self._sync_cache_gen()
                col = self.collection_name
                if not exact and col in self._cached_total_points:
                    return self._cached_total_points[col]
                if not self._client.collection_exists(col):
                    self._cached_total_points[col] = 0
                    return 0
                if not exact:
                    info = self._client.get_collection(col)
                    pts_cnt = getattr(info, "points_count", None)
                    if pts_cnt is not None:
                        cnt = int(pts_cnt)
                        self._cached_total_points[col] = cnt
                        return cnt
                cnt = int(self._client.count(col, exact=True).count)
                self._cached_total_points[col] = cnt
                return cnt
        except Exception:
            return 0

    def count_level_points(self, level: int, active_only: bool = True) -> int:
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None:
            return 0
        try:
            with self._client_lock:
                self._sync_cache_gen()
                col = self.collection_name
                cache_key = (col, int(level), bool(active_only))
                if cache_key in self._cached_level_counts:
                    return self._cached_level_counts[cache_key]
                if not self._client.collection_exists(col):
                    self._cached_level_counts[cache_key] = 0
                    return 0
                if self.total_points() <= 0:
                    self._cached_level_counts[cache_key] = 0
                    return 0
                must: list[models.Condition] = [models.FieldCondition(key="level", match=models.MatchValue(value=level))]
                if active_only:
                    must.append(models.FieldCondition(key="is_active", match=models.MatchValue(value=True)))
                cnt = int(
                    self._client.count(
                        col,
                        count_filter=models.Filter(must=must),
                        exact=True,
                    ).count
                )
                self._cached_level_counts[cache_key] = cnt
                return cnt
        except Exception:
            return 0

    def ensure_collection(
        self,
        vector_dim: int,
        recreate: bool = False,
        embedding_model: Optional[str] = None,
        model_digest: Optional[str] = None,
        query_format: Optional[str] = None,
        document_format: Optional[str] = None,
    ) -> bool:
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None or vector_dim <= 0:
            return False
        with self._client_lock:
            self.validate_model_compatibility(
                incoming_model=embedding_model,
                vector_dim=vector_dim,
                require_dense=False,
                allow_recreate=recreate,
            )
            try:
                target_name = self._target_collection_name(vector_dim)
                if recreate:
                    for col in self._client.get_collections().collections:
                        if col.name == self.collection_base or col.name.startswith(f"{self.collection_base}_d"):
                            self._client.delete(
                                collection_name=col.name,
                                points_selector=models.FilterSelector(filter=models.Filter()),
                            )
                            self._collection_meta.pop(col.name, None)
                    self._invalidate_count_cache(clear_dim=True)

                if self._client.collection_exists(target_name):
                    self.collection_name = target_name
                    if embedding_model and embedding_model != "stored":
                        formats = OllamaModel.embedding_input_formats(embedding_model)
                        existing_meta = self._collection_meta.get(target_name) or {}
                        effective_digest = (
                            model_digest
                            or existing_meta.get("model_digest")
                            or self.expected_model_digest
                        )
                        self._save_collection_metadata(
                            target_name,
                            {
                                "embedding_model": embedding_model,
                                "normalized_model": OllamaModel.normalize_embedding_model_name(embedding_model),
                                "model_digest": effective_digest,
                                "vector_dim": vector_dim,
                                "query_format": query_format or formats["query"],
                                "document_format": document_format or formats["document"],
                            },
                        )
                    return True

                current_dim = self.collection_dim()
                if current_dim is not None and current_dim != vector_dim and self.total_points() > 0 and not recreate:
                    return False

                self._client.create_collection(
                    collection_name=target_name,
                    vectors_config=models.VectorParams(
                        size=vector_dim,
                        distance=models.Distance.COSINE,
                        on_disk=True if self.qdrant_url else None,
                    ),
                    hnsw_config=models.HnswConfigDiff(
                        m=16,
                        ef_construct=100,
                        on_disk=True if self.qdrant_url else None,
                    ),
                    optimizers_config=models.OptimizersConfigDiff(
                        indexing_threshold=20000,
                    ),
                    on_disk_payload=True if self.qdrant_url else None,
                )
                self._ensure_payload_indexes(target_name)
                self.collection_name = target_name
                self._invalidate_count_cache(clear_dim=True)
                mdl_to_store = embedding_model if (embedding_model and embedding_model != "stored") else self.expected_embedding_model
                if mdl_to_store:
                    formats = OllamaModel.embedding_input_formats(mdl_to_store)
                    effective_digest = model_digest or self.expected_model_digest
                    self._save_collection_metadata(
                        target_name,
                        {
                            "embedding_model": mdl_to_store,
                            "normalized_model": OllamaModel.normalize_embedding_model_name(mdl_to_store),
                            "model_digest": effective_digest,
                            "vector_dim": vector_dim,
                            "query_format": query_format or formats["query"],
                            "document_format": document_format or formats["document"],
                        },
                    )
                return True
            except RuntimeError:
                raise
            except Exception as exc:
                self.error_detail = f"Koleksiyon hazırlanamadı: {exc}"
                return False

    def _ensure_payload_indexes(self, collection_name: str) -> None:
        if not self.qdrant_url or self._client is None:
            return
        create_idx = getattr(self._client, "create_payload_index", None)
        if not callable(create_idx):
            return
        schema_fields = (
            ("level", models.PayloadSchemaType.INTEGER),
            ("is_active", models.PayloadSchemaType.BOOL),
            ("doc_id", models.PayloadSchemaType.INTEGER),
            ("version_id", models.PayloadSchemaType.INTEGER),
        )
        for field_name, field_schema in schema_fields:
            try:
                create_idx(
                    collection_name=collection_name,
                    field_name=field_name,
                    field_schema=field_schema,
                )
            except Exception:
                pass

    def recreate_collection(
        self,
        vector_dim: int,
        embedding_model: Optional[str] = None,
        model_digest: Optional[str] = None,
    ) -> bool:
        return self.ensure_collection(
            vector_dim=vector_dim,
            recreate=True,
            embedding_model=embedding_model,
            model_digest=model_digest,
        )

    def upsert_points(
        self,
        items: list[dict[str, Any]],
        recreate_on_dim_mismatch: bool = False,
        batch_size: int = 128,
        progress_callback: Optional[Any] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> int:
        """Verilen noktaları (Seviye 1/2/3) Qdrant koleksiyonuna yazar."""
        if not items:
            return 0
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None:
            return 0
        if cancel_check is not None and cancel_check():
            raise OperationPausedError("Vektör yazımı kullanıcı tarafından duraklatıldı.")

        valid_items: list[dict[str, Any]] = []
        target_dim: Optional[int] = None
        incoming_models: set[str] = set()
        for item in items:
            vec = item.get("vector")
            if not isinstance(vec, list) or not vec:
                continue
            if target_dim is None:
                target_dim = len(vec)
            if len(vec) != target_dim:
                continue
            mdl = item.get("embedding_model")
            if mdl and str(mdl).strip() and str(mdl).strip() != "stored":
                incoming_models.add(str(mdl).strip())
            valid_items.append(item)

        if not valid_items or target_dim is None:
            return 0

        if len(incoming_models) > 1:
            normalized_set = {OllamaModel.normalize_embedding_model_name(m) for m in incoming_models}
            if len(normalized_set) > 1:
                raise RuntimeError(f"Tek toplu yazım içinde modeller karıştırılamaz: {sorted(incoming_models)}")
        incoming_model = next(iter(incoming_models), None)

        if cancel_check is not None and cancel_check():
            raise OperationPausedError("Vektör yazımı kullanıcı tarafından duraklatıldı.")

        target_col_name = self._target_collection_name(target_dim)
        with self._client_lock:
            already_verified = (
                getattr(self, "_verified_collection_key", None)
                == (target_col_name, target_dim, OllamaModel.normalize_embedding_model_name(incoming_model))
            )
            if not already_verified:
                if not self.ensure_collection(target_dim, recreate=False, embedding_model=incoming_model):
                    if recreate_on_dim_mismatch:
                        if not self.ensure_collection(target_dim, recreate=True, embedding_model=incoming_model):
                            return 0
                    else:
                        return 0
                self._verified_collection_key = (
                    self.collection_name,
                    target_dim,
                    OllamaModel.normalize_embedding_model_name(incoming_model),
                )

        points: list[models.PointStruct] = []
        for item in valid_items:
            level = int(item["level"])
            record_id = int(item["record_id"])
            raw_vid = item.get("version_id")
            item_vid = int(raw_vid) if raw_vid is not None else None
            payload = dict(item.get("payload") or {})
            payload.update({
                "level": level,
                "record_id": record_id,
                "doc_id": int(item["doc_id"]),
                "version_id": int(item_vid if item_vid is not None else 1),
                "is_active": bool(item.get("is_active", True)),
                "embedding_dim": target_dim,
            })
            item_mdl = item.get("embedding_model") or incoming_model
            if item_mdl and str(item_mdl).strip() != "stored":
                payload["embedding_model"] = str(item_mdl)
            vec_vals: list[float] = []
            vec_vals.extend(float(x) for x in item["vector"])
            points.append(
                models.PointStruct(
                    id=self.point_id(level, record_id, version_id=item_vid),
                    vector=vec_vals,
                    payload=payload,
                )
            )

        written = 0
        safe_batch = max(1, batch_size)
        total_points = len(points)
        try:
            for start in range(0, total_points, safe_batch):
                if cancel_check is not None and cancel_check():
                    raise OperationPausedError("Vektör yazımı kullanıcı tarafından duraklatıldı.")
                batch = points[start:start + safe_batch]
                with self._client_lock:
                    self._client.upsert(collection_name=self.collection_name, points=batch)
                written += len(batch)
                if progress_callback is not None:
                    try:
                        progress_callback(written, total_points)
                    except Exception:
                        pass
                if start + safe_batch < total_points and (cancel_check is not None or total_points > safe_batch):
                    time.sleep(0.002)
        finally:
            if written > 0:
                with self._client_lock:
                    self._invalidate_count_cache()
        return written

    def count_doc_version_points(
        self,
        doc_id: int,
        version_id: int,
        *,
        active_only: Optional[bool] = None,
        collection_name: Optional[str] = None,
    ) -> int:
        if not self._ready_event.is_set():
            self._wait_ready()
        col = (str(collection_name or "").strip() or self.collection_name)
        if not self.enabled or self._client is None:
            return 0
        try:
            with self._client_lock:
                if not self._client.collection_exists(col):
                    return 0
                must: list[models.Condition] = [
                    models.FieldCondition(key="doc_id", match=models.MatchValue(value=int(doc_id))),
                    models.FieldCondition(key="version_id", match=models.MatchValue(value=int(version_id))),
                ]
                if active_only is not None:
                    must.append(
                        models.FieldCondition(key="is_active", match=models.MatchValue(value=bool(active_only)))
                    )
                return int(
                    self._client.count(
                        col,
                        count_filter=models.Filter(must=must),
                        exact=True,
                    ).count
                )
        except Exception:
            return 0

    def verify_doc_version_points(self, doc_id: int, version_id: int, expected_count: int) -> bool:
        if expected_count <= 0:
            return True
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None or not self.collection_exists():
            return False
        return self.count_doc_version_points(doc_id, version_id) == int(expected_count)

    def activate_doc_version(
        self,
        doc_id: int,
        version_id: int,
        *,
        expected_count: Optional[int] = None,
    ) -> None:
        """Yeni sürüm noktalarını aktif edip doğrular; eski sürümleri SQLite yayını tamamlanana kadar sorgulanabilir bırakır."""
        if expected_count is not None and int(expected_count) <= 0:
            return
        if not self._ready_event.is_set():
            self._wait_ready()
        with self._client_lock:
            if not self.enabled or self._client is None or not self.collection_exists():
                raise RuntimeError(
                    getattr(self, "error_detail", None)
                    or "Qdrant vektör deposu erişilemiyor; yeni sürüm etkinleştirilemedi."
                )
            self._client.set_payload(
                collection_name=self.collection_name,
                payload={"is_active": True},
                points=models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            models.FieldCondition(key="doc_id", match=models.MatchValue(value=int(doc_id))),
                            models.FieldCondition(key="version_id", match=models.MatchValue(value=int(version_id))),
                        ]
                    )
                ),
            )
            self._invalidate_count_cache()
            total_pts = self.count_doc_version_points(doc_id, version_id)
            active_pts = self.count_doc_version_points(doc_id, version_id, active_only=True)
            req_count = int(expected_count) if (expected_count is not None and int(expected_count) > 0) else total_pts
            if (expected_count is not None and int(expected_count) > 0 and active_pts < req_count) or (
                total_pts > 0 and active_pts < total_pts
            ):
                raise RuntimeError(
                    f"Yeni vektör sürümü Qdrant'ta etkinleştirilemedi ({active_pts}/{max(req_count, total_pts)} etkin nokta)."
                )

    def delete_doc_version(
        self,
        doc_id: int,
        version_id: int,
        *,
        collection_name: Optional[str] = None,
    ) -> bool:
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None:
            return False
        clean_col = str(collection_name or "").strip()
        selector = models.FilterSelector(
            filter=models.Filter(
                must=[
                    models.FieldCondition(key="doc_id", match=models.MatchValue(value=int(doc_id))),
                    models.FieldCondition(key="version_id", match=models.MatchValue(value=int(version_id))),
                ]
            )
        )
        with self._client_lock:
            target_cols: list[str] = []
            if clean_col:
                target_cols.append(clean_col)
            else:
                if self.collection_name:
                    target_cols.append(self.collection_name)
                try:
                    for col_obj in self._client.get_collections().collections:
                        cname = str(col_obj.name)
                        if (cname == self.collection_base or cname.startswith(f"{self.collection_base}_d")) and cname not in target_cols:
                            target_cols.append(cname)
                except Exception:
                    pass
            deleted_any = False
            for col in target_cols:
                if not self._client.collection_exists(col):
                    continue
                self._client.delete(
                    collection_name=col,
                    points_selector=selector,
                )
                deleted_any = True
            if deleted_any:
                self._invalidate_count_cache()
        return True

    def delete_by_doc(self, doc_id: int) -> None:
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None:
            return
        try:
            with self._client_lock:
                if not self.collection_exists():
                    return
                self._client.delete(
                    collection_name=self.collection_name,
                    points_selector=models.FilterSelector(
                        filter=models.Filter(
                            must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=int(doc_id)))]
                        )
                    ),
                )
                self._invalidate_count_cache()
        except Exception:
            pass

    def delete_obsolete_doc_versions(self, doc_id: int, version_id: int) -> None:
        """Retain the newly written version; propagate failures for retry."""
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None:
            return
        with self._client_lock:
            if not self.collection_exists():
                return
            self._client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(filter=models.Filter(
                    must=[models.FieldCondition(key="doc_id", match=models.MatchValue(value=int(doc_id)))],
                    must_not=[models.FieldCondition(key="version_id", match=models.MatchValue(value=int(version_id)))],
                )),
            )
            self._invalidate_count_cache()

    def delete_level_records(self, level: int, record_ids: list[int], version_id: Optional[int] = None) -> None:
        if not record_ids:
            return
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None:
            return
        try:
            with self._client_lock:
                if not self.collection_exists():
                    return
                if version_id is not None:
                    ids: list[int | str | uuid.UUID] = []
                    ids.extend(self.point_id(level, int(rid), version_id=int(version_id)) for rid in record_ids)
                    self._client.delete(
                        collection_name=self.collection_name,
                        points_selector=models.PointIdsList(points=ids),
                    )
                else:
                    self._client.delete(
                        collection_name=self.collection_name,
                        points_selector=models.FilterSelector(
                            filter=models.Filter(
                                must=[
                                    models.FieldCondition(key="level", match=models.MatchValue(value=int(level))),
                                    models.FieldCondition(
                                        key="record_id",
                                        match=models.MatchAny(any=[int(rid) for rid in record_ids]),
                                    ),
                                ]
                            )
                        ),
                    )
                self._invalidate_count_cache()
        except Exception:
            pass

    def search(
        self,
        query_vector: list[float],
        level: int,
        limit: int = 10,
        doc_ids: Optional[list[int]] = None,
        min_score: float = 0.0,
        exclude_doc_versions: Optional[Sequence[tuple[int, int]]] = None,
        timeout: Optional[float] = None,
    ) -> list[dict[str, Any]]:
        if not query_vector or limit <= 0:
            return []
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled or self._client is None:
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

        must_not: list[models.Condition] = []
        if exclude_doc_versions:
            seen_ex: set[tuple[int, int]] = set()
            for ex_doc_id, ex_ver_id in exclude_doc_versions:
                pair = (int(ex_doc_id), int(ex_ver_id))
                if pair in seen_ex:
                    continue
                seen_ex.add(pair)
                must_not.append(
                    models.Filter(
                        must=[
                            models.FieldCondition(key="doc_id", match=models.MatchValue(value=pair[0])),
                            models.FieldCondition(key="version_id", match=models.MatchValue(value=pair[1])),
                        ]
                    )
                )

        q_filter = models.Filter(must=must, must_not=must_not) if must_not else models.Filter(must=must)
        q_vec_vals: list[float] = []
        q_vec_vals.extend(float(x) for x in query_vector)
        try:
            with self._client_lock:
                if not self.collection_exists():
                    return []
                col_dim = self.collection_dim()
                if col_dim != len(query_vector):
                    return []
                qp_kwargs: dict[str, Any] = {
                    "collection_name": self.collection_name,
                    "query": q_vec_vals,
                    "query_filter": q_filter,
                    "limit": limit,
                    "with_payload": True,
                    "score_threshold": min_score if min_score > 0.0 else None,
                }
                if self.qdrant_url and timeout is not None and timeout > 0:
                    qp_kwargs["timeout"] = int(max(1, math.ceil(float(timeout))))
                try:
                    response = self._client.query_points(**qp_kwargs)
                except TypeError:
                    qp_kwargs.pop("timeout", None)
                    response = self._client.query_points(**qp_kwargs)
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

    @staticmethod
    def _build_point_from_row(
        level: int,
        row: dict[str, Any],
        vec: list[float],
        embedding_model_label: Optional[str],
    ) -> dict[str, Any]:
        id_key = "chunk_id" if level == 3 and "chunk_id" in row else "id"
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

        eff_mdl = row.get("embedding_model") or embedding_model_label
        return {
            "level": level,
            "record_id": int(row[id_key]),
            "doc_id": int(row["doc_id"]),
            "version_id": int(row.get("version_id") or 1),
            "vector": [float(x) for x in vec],
            "embedding_model": eff_mdl,
            "payload": payload,
        }

    def sync_from_catalog(
        self,
        catalog: Any,
        force_recreate: bool = False,
        embedding_model_label: Optional[str] = None,
        page_size: int = 256,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """SQLite katalogundaki aktif 3 seviye vektörleri sayfalı olarak Qdrant ile senkronize eder."""
        if not self._ready_event.is_set():
            self._wait_ready()
        if not self.enabled:
            return {"synced": 0, "skipped": 0, "vector_dim": None, "enabled": False}

        if cancel_check and cancel_check():
            return {"cancelled": True}
        cat_meta = catalog.get_active_embedding_metadata() if hasattr(catalog, "get_active_embedding_metadata") else {}
        if cat_meta.get("mixed_models"):
            raise RuntimeError(
                f"Katalogda birden fazla embedding modeli karışmış ({cat_meta.get('observed_models')}); "
                "kontrollü yeniden indeksleme gerekli."
            )
        effective_label = embedding_model_label or cat_meta.get("effective_model")
        if (
            not force_recreate
            and self.expected_embedding_model
            and effective_label
            and str(effective_label).strip() != "stored"
            and not str(effective_label).startswith("deterministic-hash-")
            and not OllamaModel.embedding_models_match(self.expected_embedding_model, effective_label)
        ):
            return {
                "synced": 0,
                "skipped": 0,
                "vector_dim": self.collection_dim(),
                "embedding_model": effective_label,
                "skipped_reason": "model_mismatch_awaiting_reindex",
                "enabled": True,
            }

        # For small catalogs or tests with mocked get_active_* methods, keep fast path;
        # for larger catalogs use paginated keyset iteration.
        dim_counts: dict[int, int] = {}
        sample_dims = cat_meta.get("observed_dims") or []
        total_active = sum(
            catalog.get_embedding_level_stats(lvl)["active_rows"]
            for lvl in (1, 2, 3)
        ) if hasattr(catalog, "iter_active_embedding_pages") and hasattr(catalog, "get_embedding_level_stats") else 0

        if total_active > 500 and len(sample_dims) == 1:
            target_dim = int(sample_dims[0])
            if force_recreate:
                self.recreate_collection(target_dim, embedding_model=effective_label)
            else:
                self.validate_model_compatibility(
                    incoming_model=effective_label,
                    vector_dim=target_dim,
                    allow_recreate=False,
                )
            synced = 0
            skipped = 0
            for lvl in (1, 2, 3):
                for page in catalog.iter_active_embedding_pages(lvl, page_size=page_size):
                    batch_items: list[dict[str, Any]] = []
                    for row in page:
                        raw = row.get("embedding_json")
                        if not raw:
                            continue
                        try:
                            vec = json.loads(raw)
                        except Exception:
                            skipped += 1
                            continue
                        if not isinstance(vec, list) or len(vec) != target_dim:
                            skipped += 1
                            continue
                        batch_items.append(self._build_point_from_row(lvl, row, vec, effective_label))
                    if cancel_check and cancel_check():
                        return {"cancelled": True, "synced": synced}
                    if batch_items:
                        synced += self.upsert_points(batch_items, recreate_on_dim_mismatch=False, batch_size=page_size)
            return {
                "synced": synced,
                "skipped": skipped,
                "vector_dim": target_dim,
                "embedding_model": effective_label,
                "enabled": True,
            }

        candidates: list[dict[str, Any]] = []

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
                candidates.append(self._build_point_from_row(level, row, vec, effective_label))

        _collect(1, catalog.get_active_document_profile_rows(), "id")
        _collect(2, catalog.get_active_section_profile_rows(), "id")
        _collect(3, catalog.get_all_indexed_chunks_with_embeddings(), "chunk_id")

        if cancel_check and cancel_check():
            return {"cancelled": True}
        if not candidates:
            if force_recreate and self.collection_exists():
                with self._client_lock:
                    self._client.delete(
                        collection_name=self.collection_name,
                        points_selector=models.FilterSelector(filter=models.Filter()),
                    )
                    self._invalidate_count_cache()
            return {"synced": 0, "skipped": 0, "vector_dim": self.collection_dim(), "enabled": True}

        target_dim = max(dim_counts.items(), key=lambda item: item[1])[0]
        matching = [c for c in candidates if len(c["vector"]) == target_dim]
        skipped = len(candidates) - len(matching)

        if force_recreate:
            self.recreate_collection(target_dim, embedding_model=effective_label)

        written = self.upsert_points(matching, recreate_on_dim_mismatch=force_recreate)
        return {
            "synced": written,
            "skipped": skipped,
            "vector_dim": target_dim,
            "embedding_model": effective_label,
            "enabled": True,
        }

    def status(self, *, include_level_counts: bool = True) -> dict[str, Any]:
        if not self._ready_event.is_set() and self._connecting:
            return {
                "backend": "qdrant",
                "enabled": False,
                "mode": "warming_up",
                "warming_up": True,
                "location": str(self.storage_path) if self.storage_path else (self.qdrant_url or ":memory:"),
                "collection_name": self.collection_name,
                "vector_dim": None,
                "embedding_model": self.expected_embedding_model,
                "model_digest": self.expected_model_digest,
                "query_format": None,
                "document_format": None,
                "points_count": 0,
                "level_counts": {"level1": 0, "level2": 0, "level3": 0} if include_level_counts else None,
                "error_detail": None,
            }
        col_dim = self.collection_dim()
        total = self.total_points()
        meta = self.collection_metadata()
        level_counts = (
            {
                "level1": self.count_level_points(1) if total else 0,
                "level2": self.count_level_points(2) if total else 0,
                "level3": self.count_level_points(3) if total else 0,
            }
            if include_level_counts
            else None
        )
        return {
            "backend": "qdrant",
            "enabled": self.enabled,
            "mode": self.mode,
            "warming_up": False,
            "location": str(self.storage_path) if self.storage_path else (self.qdrant_url or ":memory:"),
            "collection_name": self.collection_name,
            "vector_dim": col_dim,
            "embedding_model": meta.get("embedding_model"),
            "model_digest": meta.get("model_digest"),
            "query_format": meta.get("query_format"),
            "document_format": meta.get("document_format"),
            "points_count": total,
            "level_counts": level_counts,
            "error_detail": self.error_detail,
        }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._connecting and not self._ready_event.is_set():
            self._ready_event.wait(timeout=15.0)
        if self._shared_registry_key is not None:
            with _REGISTRY_LOCK:
                entry = _LOCAL_CLIENT_REGISTRY.get(self._shared_registry_key)
                if entry is not None:
                    client, count, lock = entry
                    if count <= 1:
                        _LOCAL_CLIENT_REGISTRY.pop(self._shared_registry_key, None)
                        try:
                            with lock:
                                client.close()
                        except Exception:
                            pass
                    else:
                        _LOCAL_CLIENT_REGISTRY[self._shared_registry_key] = (client, count - 1, lock)
        elif self._client is not None:
            try:
                with self._client_lock:
                    self._client.close()
            except Exception:
                pass
        self._client = None


def _format_row_text_and_title(level: int, row: dict[str, Any]) -> tuple[str, Optional[str]]:
    if level == 1:
        text = (
            f"{row.get('subject') or ''} {row.get('purpose') or ''} {row.get('scope') or ''} "
            f"{row.get('overall_summary') or ''} "
            f"{' '.join(str(x) for x in json.loads(row.get('key_entities_json') or '[]'))} "
            f"{' '.join(str(x) for x in json.loads(row.get('related_project_codes_json') or '[]'))}"
        ).strip()[:2000]
        title = str(row.get("file_name") or row.get("subject") or "").strip() or None
        return text, title
    if level == 2:
        text = (
            f"{row.get('section_title') or ''} {row.get('section_path') or ''} {row.get('summary') or ''} "
            f"{' '.join(str(x) for x in json.loads(row.get('key_concepts_json') or '[]'))} "
            f"{' '.join(str(x) for x in json.loads(row.get('key_amounts_json') or '[]'))} "
            f"{' '.join(str(x) for x in json.loads(row.get('key_dates_json') or '[]'))}"
        ).strip()[:1500]
        title = str(row.get("section_title") or row.get("file_name") or "").strip() or None
        return text, title
    text = str(row.get("text") or "")
    fname = str(row.get("file_name") or "").strip()
    sec = str(row.get("section_title") or "").strip()
    title = f"{fname} - {sec}".strip(" -") if (fname or sec) else None
    return text, title


def sync_catalog_vectors(
    catalog: Any,
    ollama: Any,
    vector_store: Optional[VectorStoreService] = None,
    reindex_all: bool = False,
    batch_size: int = 32,
    use_remote_if_available: bool = True,
    require_dense: bool = False,
    resume: bool = False,
    checkpoint_per_batch: Optional[bool] = None,
    job_key: Optional[str] = None,
    page_size: int = 256,
    model_digest: Optional[str] = None,
    stop_after_batches: Optional[int] = None,
    progress_callback: Optional[Any] = None,
) -> dict[str, Any]:
    """Eksik veya tüm aktif L1/L2/L3 kayıtları için vektör üretir, SQLite ve Qdrant'ı senkronize eder.

    Büyük kataloglarda veya `resume=True` / `checkpoint_per_batch=True` modunda sayfalayarak
    ve SQLite + Qdrant eşleşmesini her grupta doğrulayarak kesintiden devam edilebilir biçimde çalışır.
    """
    if vector_store is not None:
        if hasattr(vector_store, "ensure_ready"):
            vector_store.ensure_ready()
        if not vector_store.enabled:
            raise RuntimeError("Qdrant erişilemiyor; vektör yenileme başlatılmadı.")

    is_eg2 = OllamaModel.is_embeddinggemma2_model(getattr(ollama, "embedding_model", ""))
    effective_require_dense = bool(require_dense or is_eg2)
    readiness = ollama.embedding_readiness() if hasattr(ollama, "embedding_readiness") else {}
    live_digest = (
        ollama.get_live_embedding_digest(force_refresh=True)
        if hasattr(ollama, "get_live_embedding_digest")
        else readiness.get("model_digest")
    )
    resolved_digest = model_digest or live_digest or readiness.get("model_digest")
    expected_profile_digest = (
        getattr(vector_store, "expected_model_digest", None)
        or getattr(ollama, "expected_model_digest", None)
    )
    recorded_cat_digest = (
        catalog.get_recorded_embedding_digest()
        if hasattr(catalog, "get_recorded_embedding_digest")
        else None
    )
    formats = OllamaModel.embedding_input_formats(getattr(ollama, "embedding_model", ""))

    if expected_profile_digest and resolved_digest and str(expected_profile_digest).strip() != str(resolved_digest).strip():
        raise RuntimeError(
            f"Model ağırlık özeti (digest) profil beklentisiyle uyuşmuyor: "
            f"beklenen_profil_digest='{expected_profile_digest}', canlı_model_digest='{resolved_digest}'. "
            f"Yeniden indeksleme başlatılmadı."
        )
    if not reindex_all and recorded_cat_digest and resolved_digest and str(recorded_cat_digest).strip() != str(resolved_digest).strip():
        raise RuntimeError(
            f"Model ağırlık özeti (digest) SQLite katalog kaydıyla uyuşmuyor: "
            f"katalog_digest='{recorded_cat_digest}', canlı_model_digest='{resolved_digest}'. "
            f"Yazma durduruldu."
        )

    level_stats = {
        lvl: catalog.get_embedding_level_stats(lvl)
        for lvl in (1, 2, 3)
    }
    total_active_count = sum(level_stats[lvl]["active_rows"] for lvl in (1, 2, 3))
    use_paginated = (
        bool(resume)
        or (checkpoint_per_batch is True)
        or (checkpoint_per_batch is None and total_active_count > 500)
    )

    cat_meta = catalog.get_active_embedding_metadata() if hasattr(catalog, "get_active_embedding_metadata") else {}
    protect_dense = any(d != ollama.vector_dim for d in (cat_meta.get("observed_dims") or []))

    chosen_model: Optional[str] = None
    chosen_dim: Optional[int] = None

    def validate_batch(rows_count: int, vectors: list[list[float]], label: str) -> None:
        nonlocal chosen_model, chosen_dim
        if len(vectors) != rows_count or not vectors:
            raise RuntimeError("Embedding çıktısı eksik; mevcut indeks korunuyor.")
        dim = len(vectors[0])
        if not dim or any(len(v) != dim for v in vectors):
            raise RuntimeError("Embedding boyutları tutarsız; mevcut indeks korunuyor.")
        for v in vectors:
            sq = 0.0
            for x in v:
                fx = float(x)
                if not math.isfinite(fx):
                    raise RuntimeError("Embedding sonlu olmayan sayı içeriyor; mevcut indeks korunuyor.")
                sq += fx * fx
            if sq <= 1e-12:
                raise RuntimeError("Embedding sıfır normlu vektör içeriyor; mevcut indeks korunuyor.")
        if (effective_require_dense or protect_dense) and str(label).startswith("deterministic-hash-"):
            raise RuntimeError("Yerel embedding modeli erişilemiyor; gerçek vektörler hash yedeğiyle değiştirilmeyecek.")
        if chosen_model is not None and (chosen_model != label or chosen_dim != dim):
            raise RuntimeError("İşlem sırasında embedding modeli değişti; mevcut indeks korunuyor.")
        chosen_model, chosen_dim = label, dim

    # Probe once upfront when reindexing, requiring dense, or any missing vectors exist
    needs_probe = bool(reindex_all or effective_require_dense or resume or use_paginated)
    if not needs_probe:
        probe_check = catalog._conn.execute(
            """
            SELECT 1 FROM chunks c
            JOIN document_versions v ON v.id = c.version_id
            JOIN documents d ON d.id = c.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0 AND d.is_indexed = 1 AND c.embedding_json IS NULL
            LIMIT 1
            """
        ).fetchone()
        needs_probe = probe_check is not None

    probe_model = f"deterministic-hash-{ollama.vector_dim}"
    target_dim: Optional[int] = None
    if needs_probe and total_active_count > 0:
        probe_vecs, probe_model = ollama.embed_texts(
            ["istanbulzemin"], use_remote_if_available=use_remote_if_available, batch_size=1
        )
        validate_batch(1, probe_vecs, probe_model)
        target_dim = len(probe_vecs[0])
    elif not use_paginated:
        l1_rows = catalog.get_active_document_profile_rows()
        l2_rows = catalog.get_active_section_profile_rows()
        l3_rows = catalog.get_all_indexed_chunks_with_embeddings()
        if any(not r.get("embedding_json") for r in l1_rows + l2_rows + l3_rows):
            probe_vecs, probe_model = ollama.embed_texts(
                ["istanbulzemin"], use_remote_if_available=use_remote_if_available, batch_size=1
            )
            validate_batch(1, probe_vecs, probe_model)
            target_dim = len(probe_vecs[0])

    if not resolved_digest:
        resolved_digest = getattr(ollama, "last_embed_model_digest", None)

    # Validate target Qdrant collection compatibility BEFORE mutating SQLite or Qdrant
    if vector_store is not None and target_dim is not None:
        allow_recreate_target = bool(reindex_all and not resume)
        vector_store.validate_model_compatibility(
            incoming_model=probe_model,
            vector_dim=target_dim,
            require_dense=effective_require_dense,
            allow_recreate=allow_recreate_target,
            incoming_digest=resolved_digest,
            catalog_digest=None if reindex_all else recorded_cat_digest,
        )

    if use_paginated and total_active_count > 0 and target_dim is not None:
        import time as _time
        run_t0 = _time.perf_counter()
        active_job_key = job_key or f"reindex:{probe_model}:d{target_dim}:{vector_store.collection_base if vector_store else 'sqlite'}"
        cp = catalog.get_vector_reindex_checkpoint(active_job_key) if resume else None

        start_level = 1
        start_after_id = 0
        processed_counts = {1: 0, 2: 0, 3: 0}
        resumed_from_checkpoint = False
        prior_duration_sec = 0.0
        prior_run_count = 0
        duration_estimated = False

        if resume and cp is not None:
            if not OllamaModel.embedding_models_match(cp.get("target_model"), probe_model) or cp.get("target_dim") != target_dim:
                raise RuntimeError(
                    f"Kaldığı yerden devam (resume) reddedildi: checkpoint='{cp.get('target_model')}@{cp.get('target_dim')}', "
                    f"aktif='{probe_model}@{target_dim}'."
                )
            cp_digest = str(cp.get("model_digest") or "").strip() or None
            if cp_digest and resolved_digest and cp_digest != str(resolved_digest).strip():
                raise RuntimeError(
                    f"Kaldığı yerden devam (resume) reddedildi: checkpoint model_digest='{cp_digest}', "
                    f"canlı_model_digest='{resolved_digest}'."
                )
            prior_duration_sec = float(cp.get("cumulative_duration_sec") or 0.0)
            prior_run_count = int(cp.get("run_count") or 0)
            prior_processed_sum = (
                int(cp.get("processed_l1") or 0)
                + int(cp.get("processed_l2") or 0)
                + int(cp.get("processed_l3") or 0)
            )
            if prior_processed_sum > 0 and prior_duration_sec <= 0.0:
                duration_estimated = True
            if cp.get("status") == "completed" and not reindex_all:
                start_level = 4
                processed_counts = {
                    1: int(cp.get("processed_l1") or 0),
                    2: int(cp.get("processed_l2") or 0),
                    3: int(cp.get("processed_l3") or 0),
                }
                resumed_from_checkpoint = True
            else:
                start_level = int(cp.get("current_level") or 1)
                start_after_id = int(cp.get("last_record_id") or 0)
                processed_counts = {
                    1: int(cp.get("processed_l1") or 0),
                    2: int(cp.get("processed_l2") or 0),
                    3: int(cp.get("processed_l3") or 0),
                }
                resumed_from_checkpoint = True

        this_run_number = prior_run_count + 1

        # Ensure collection exists BEFORE writing; never delete completed collection on resume!
        if vector_store is not None:
            if reindex_all and not resumed_from_checkpoint and not resume:
                if not vector_store.recreate_collection(
                    target_dim,
                    embedding_model=probe_model,
                    model_digest=resolved_digest,
                ):
                    raise RuntimeError("Qdrant aday koleksiyonu oluşturulamadı.")
            else:
                if not vector_store.ensure_collection(
                    target_dim,
                    recreate=False,
                    embedding_model=probe_model,
                    model_digest=resolved_digest,
                    query_format=formats["query"],
                    document_format=formats["document"],
                ):
                    raise RuntimeError("Qdrant hedef koleksiyonu hazırlanamadı.")

        table_by_level = {1: "document_profiles", 2: "section_profiles", 3: "chunks"}
        updated_now = {"level1": 0, "level2": 0, "level3": 0}
        skipped_matching = {"level1": 0, "level2": 0, "level3": 0}
        batches_executed = 0

        for lvl in (1, 2, 3):
            if lvl < start_level:
                continue
            lvl_key = f"level{lvl}"
            table_name = table_by_level[lvl]
            after_id = start_after_id if lvl == start_level else 0

            for page in catalog.iter_active_embedding_pages(lvl, page_size=max(batch_size, page_size), after_id=after_id):
                for b_start in range(0, len(page), max(1, batch_size)):
                    batch_rows = page[b_start:b_start + max(1, batch_size)]
                    if not reindex_all and not resumed_from_checkpoint:
                        todo_rows = [
                            r for r in batch_rows
                            if not (
                                r.get("embedding_json")
                                and r.get("embedding_dim") == target_dim
                                and OllamaModel.embedding_models_match(r.get("embedding_model"), probe_model)
                            )
                        ]
                        skipped_matching[lvl_key] += len(batch_rows) - len(todo_rows)
                    else:
                        todo_rows = batch_rows

                    if todo_rows:
                        formatted_pairs = [_format_row_text_and_title(lvl, r) for r in todo_rows]
                        texts = [p[0] for p in formatted_pairs]
                        titles = [p[1] for p in formatted_pairs]
                        embed_kwargs: dict[str, Any] = {
                            "use_remote_if_available": use_remote_if_available,
                            "batch_size": min(max(1, batch_size), 64),
                        }
                        if is_eg2:
                            embed_kwargs["input_role"] = "document"
                            embed_kwargs["titles"] = titles
                        vecs, batch_model_used = ollama.embed_texts(texts, **embed_kwargs)
                        validate_batch(len(todo_rows), vecs, batch_model_used)

                        pairs = [(int(r["record_id"]), vec) for r, vec in zip(todo_rows, vecs)]
                        if vector_store is not None:
                            q_items = [
                                VectorStoreService._build_point_from_row(lvl, r, vec, batch_model_used)
                                for r, vec in zip(todo_rows, vecs)
                            ]
                            for qi in q_items:
                                qi["embedding_model"] = batch_model_used
                            written_q = vector_store.upsert_points(
                                q_items,
                                recreate_on_dim_mismatch=False,
                                batch_size=max(1, batch_size),
                            )
                            if written_q != len(q_items):
                                raise RuntimeError(
                                    f"Qdrant grup yazımı eksik ({written_q}/{len(q_items)}); checkpoint ilerletilmedi."
                                )

                        written_sql = catalog.update_embeddings_batch(
                            table_name,
                            pairs,
                            embedding_model=batch_model_used,
                        )
                        if written_sql != len(pairs):
                            raise RuntimeError(
                                f"SQLite grup yazımı eksik ({written_sql}/{len(pairs)}); checkpoint ilerletilmedi."
                            )
                        updated_now[lvl_key] += written_sql

                    processed_counts[lvl] = min(
                        level_stats[lvl]["active_rows"],
                        processed_counts[lvl] + len(batch_rows),
                    )
                    last_id = int(batch_rows[-1]["record_id"])
                    elapsed_so_far = max(0.0, _time.perf_counter() - run_t0)
                    catalog.upsert_vector_reindex_checkpoint(
                        job_key=active_job_key,
                        target_model=probe_model,
                        model_digest=resolved_digest,
                        target_dim=target_dim,
                        query_format=formats["query"],
                        document_format=formats["document"],
                        collection_name=vector_store.collection_name if vector_store else None,
                        current_level=lvl,
                        last_record_id=last_id,
                        processed_l1=processed_counts[1],
                        processed_l2=processed_counts[2],
                        processed_l3=processed_counts[3],
                        status="in_progress",
                        cumulative_duration_sec=round(prior_duration_sec + elapsed_so_far, 4),
                        run_count=this_run_number,
                    )
                    batches_executed += 1
                    if progress_callback is not None:
                        progress_callback(lvl, processed_counts[lvl], level_stats[lvl]["active_rows"])
                    if stop_after_batches is not None and batches_executed >= int(stop_after_batches):
                        raise InterruptedError(
                            f"İndeksleme {batches_executed} gruptan sonra kontrollü olarak durduruldu (L{lvl} id={last_id})."
                        )

        run_duration_sec = round(max(0.0001, _time.perf_counter() - run_t0), 4)
        total_cumulative_duration_sec = round(prior_duration_sec + run_duration_sec, 4)

        catalog.record_embedding_profile_version(
            embedding_model=probe_model,
            embedding_digest=resolved_digest,
            embedding_dim=target_dim,
            query_format=formats["query"],
            document_format=formats["document"],
        )
        catalog.upsert_vector_reindex_checkpoint(
            job_key=active_job_key,
            target_model=probe_model,
            model_digest=resolved_digest,
            target_dim=target_dim,
            query_format=formats["query"],
            document_format=formats["document"],
            collection_name=vector_store.collection_name if vector_store else None,
            current_level=3,
            last_record_id=processed_counts[3],
            processed_l1=processed_counts[1],
            processed_l2=processed_counts[2],
            processed_l3=processed_counts[3],
            status="completed",
            cumulative_duration_sec=total_cumulative_duration_sec,
            run_count=this_run_number,
        )

        # Verify SQLite and Qdrant parity across all active L1/L2/L3 records
        post_stats = {
            lvl: catalog.get_embedding_level_stats(lvl, target_model=probe_model, target_dim=target_dim)
            for lvl in (1, 2, 3)
        }
        qdrant_sync: dict[str, Any] = {
            "synced": 0,
            "skipped": sum(skipped_matching.values()),
            "vector_dim": target_dim,
            "embedding_model": probe_model,
            "enabled": bool(vector_store is not None and vector_store.enabled),
        }
        parity: dict[str, Any] = {}
        for lvl in (1, 2, 3):
            expected_active = post_stats[lvl]["active_rows"]
            sql_matched = post_stats[lvl]["already_matched"]
            q_cnt = vector_store.count_level_points(lvl, active_only=True) if (vector_store and vector_store.enabled) else expected_active
            qdrant_sync["synced"] += q_cnt if (vector_store and vector_store.enabled) else 0
            parity[f"level{lvl}"] = {
                "expected_active": expected_active,
                "inactive_rows": post_stats[lvl]["inactive_rows"],
                "empty_text_rows": post_stats[lvl]["empty_text_rows"],
                "sqlite_matched": sql_matched,
                "qdrant_active": q_cnt,
                "parity_ok": (sql_matched == expected_active) and (q_cnt == expected_active),
            }
            if not parity[f"level{lvl}"]["parity_ok"]:
                raise RuntimeError(
                    f"L{lvl} indeks eşleşme hatası: beklenen={expected_active}, sqlite={sql_matched}, qdrant={q_cnt}"
                )

        run_updated_records = sum(int(v) for v in updated_now.values())
        unique_completed_records = sum(int(post_stats[lvl]["already_matched"]) for lvl in (1, 2, 3))
        total_active_records = sum(int(post_stats[lvl]["active_rows"]) for lvl in (1, 2, 3))
        run_rps = round(run_updated_records / max(0.001, run_duration_sec), 2) if run_updated_records > 0 else 0.0
        cum_rps = (
            round(unique_completed_records / max(0.001, total_cumulative_duration_sec), 2)
            if (unique_completed_records > 0 and not duration_estimated)
            else None
        )

        return {
            "updated": updated_now,
            "run_updated_records": run_updated_records,
            "run_duration_sec": round(run_duration_sec, 3),
            "run_records_per_sec": run_rps,
            "job_totals": {
                "unique_completed_records": unique_completed_records,
                "total_active_records": total_active_records,
                "cumulative_duration_sec": round(total_cumulative_duration_sec, 3),
                "cumulative_records_per_sec": cum_rps,
                "run_count": this_run_number,
                "duration_estimated": duration_estimated,
            },
            "total_active": {f"level{lvl}": post_stats[lvl]["active_rows"] for lvl in (1, 2, 3)},
            "inactive": {f"level{lvl}": post_stats[lvl]["inactive_rows"] for lvl in (1, 2, 3)},
            "empty_text": {f"level{lvl}": post_stats[lvl]["empty_text_rows"] for lvl in (1, 2, 3)},
            "embedding_model": probe_model,
            "model_digest": resolved_digest,
            "vector_dim": target_dim,
            "query_format": formats["query"],
            "document_format": formats["document"],
            "resumed_from_checkpoint": resumed_from_checkpoint,
            "checkpoint_job_key": active_job_key,
            "parity": parity,
            "qdrant": qdrant_sync,
        }

    # --- Legacy / small single-transaction atomic path (preserves full rollback on mid-batch failure) ---
    l1_rows = catalog.get_active_document_profile_rows()
    l2_rows = catalog.get_active_section_profile_rows()
    l3_rows = catalog.get_all_indexed_chunks_with_embeddings()

    def _needs_embed(row: dict[str, Any], t_dim: Optional[int]) -> bool:
        raw_emb = row.get("embedding_json")
        if reindex_all or not raw_emb:
            return True
        if t_dim is None:
            return False
        if row.get("embedding_model") and probe_model and not OllamaModel.embedding_models_match(row.get("embedding_model"), probe_model):
            return True
        try:
            vec = json.loads(raw_emb)
            return not isinstance(vec, list) or len(vec) != t_dim
        except Exception:
            return True

    l1_todo = [r for r in l1_rows if _needs_embed(r, target_dim)]
    l2_todo = [r for r in l2_rows if _needs_embed(r, target_dim)]
    l3_todo = [r for r in l3_rows if _needs_embed(r, target_dim)]

    pending_writes = []
    updated = {"level1": 0, "level2": 0, "level3": 0}
    model_used = probe_model

    for lvl, table_name, todo_rows, id_col in (
        (1, "document_profiles", l1_todo, "id"),
        (2, "section_profiles", l2_todo, "id"),
        (3, "chunks", l3_todo, "chunk_id"),
    ):
        if not todo_rows:
            continue
        formatted_pairs = [_format_row_text_and_title(lvl, r) for r in todo_rows]
        texts = [p[0] for p in formatted_pairs]
        titles = [p[1] for p in formatted_pairs]
        embed_kwargs: dict[str, Any] = {"use_remote_if_available": use_remote_if_available, "batch_size": batch_size}
        if is_eg2:
            embed_kwargs["input_role"] = "document"
            embed_kwargs["titles"] = titles
        vecs, model_used = ollama.embed_texts(texts, **embed_kwargs)
        validate_batch(len(todo_rows), vecs, model_used)
        pairs = [(int(r[id_col]), vec) for r, vec in zip(todo_rows, vecs)]
        pending_writes.append((f"level{lvl}", table_name, pairs))

    with catalog.atomic():
        for level_key, table, pairs in pending_writes:
            updated[level_key] = catalog.update_embeddings_batch(table, pairs, embedding_model=model_used)
        if pending_writes:
            catalog.record_embedding_profile_version(
                embedding_model=model_used,
                embedding_digest=resolved_digest,
                embedding_dim=chosen_dim,
                query_format=formats["query"],
                document_format=formats["document"],
            )

    qdrant_sync = {"synced": 0, "skipped": 0, "vector_dim": None, "enabled": False}
    if vector_store is not None and vector_store.enabled:
        sync_label = model_used if (l1_todo or l2_todo or l3_todo) else None
        qdrant_sync = vector_store.sync_from_catalog(
            catalog,
            force_recreate=reindex_all,
            embedding_model_label=sync_label,
        )
        expected = len(l1_rows) + len(l2_rows) + len(l3_rows)
        if qdrant_sync["synced"] != expected or qdrant_sync["skipped"]:
            raise RuntimeError("Qdrant senkronizasyonu eksik; SQLite vektörleri korunuyor, indeks yeniden kurulmalı.")

    run_updated_records = sum(int(v) for v in updated.values())
    total_active_records = len(l1_rows) + len(l2_rows) + len(l3_rows)
    return {
        "updated": updated,
        "run_updated_records": run_updated_records,
        "job_totals": {
            "unique_completed_records": total_active_records,
            "total_active_records": total_active_records,
            "run_count": 1,
            "duration_estimated": False,
        },
        "total_active": {"level1": len(l1_rows), "level2": len(l2_rows), "level3": len(l3_rows)},
        "inactive": {f"level{lvl}": level_stats[lvl]["inactive_rows"] for lvl in (1, 2, 3)},
        "empty_text": {f"level{lvl}": level_stats[lvl]["empty_text_rows"] for lvl in (1, 2, 3)},
        "embedding_model": model_used,
        "model_digest": resolved_digest,
        "vector_dim": chosen_dim or qdrant_sync.get("vector_dim"),
        "query_format": formats["query"],
        "document_format": formats["document"],
        "qdrant": qdrant_sync,
    }

