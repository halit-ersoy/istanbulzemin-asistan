"""İstanbulzemin AI — Üç Seviyeli Hibrit Arama Motoru Servisi (Faz 4).

Özellikler:
1. Üç Seviyeli Arama (RAPTOR Hiyerarşisi):
   - Seviye 1: Belge Anlam Kartları (document_profiles) - Konu, amaç, kapsam ve genel özet
   - Seviye 2: Bölüm Anlam Kartları (section_profiles) - Bölüm özeti, kavramlar, tutarlar, tarihler
   - Seviye 3: Orijinal Metin Parçaları (chunks & cells) - FTS5 + Yoğun Vektör Arama
2. Çok Seviyeli Ağırlıklı Reciprocal Rank Fusion (RRF):
   - Her seviyedeki sonuçları kendi sıralama ağırlığıyla normalize eder.
   - Varsayılan ağırlıklar: Seviye 1 (1.0), Seviye 2 (1.2), Seviye 3 (1.5).
3. Belge Çeşitliliği & Gruplama (Diversity / Anti-Clumping):
   - Tek bir uzun belgenin tüm top-K sıralamasını tekeline almasını önler.
   - Belge başına maksimum parça sınırı (`max_per_document`) ve dengeli dağılım sağlar.
4. Kaynak ve Hiyerarşi Bütünlüğü:
   - Sonuçlar kök belge, bölüm ve sayfa bilgileriyle etiketlenir.
"""

from __future__ import annotations

import inspect
import json
import re
from typing import Any, Optional

from models.catalog_model import CatalogModel, normalize_turkish
from models.ollama_model import OllamaModel
from services.answer_validation import (
    _extract_case_person_and_context,
    _extract_davalar_person_from_path,
    _extract_folder_path,
    _extract_multiword_org_phrases,
    _fold_tr,
    _is_geotech_or_indirect_report,
    _is_hq_address_only_site_mismatch,
    _is_invoice_hakedis_query_text,
    _is_lawsuit_query_text,
    _is_person_hr_query_text,
    _names_match_folded,
    _narrow_archive_rel_path,
    _text_matches_org_phrase,
)
from services.retrieval_ranking import document_reference_boosts
from services.vector_store_service import VectorStoreService


_RETRIEVAL_STOPWORDS = {
    "ve", "veya", "ile", "icin", "olan", "bir", "bu", "su", "var", "yok",
    "mi", "mu", "midir", "mudur", "nedir", "nelerdir", "nasil", "kac", "hangi",
    "arsiv", "arsivde", "yer", "aliyor", "belge", "belgesi", "dosya", "dosyasi",
}


def _count_card_token_matches(query: str, normalized_card: str) -> float:
    norm_q = normalize_turkish(query.lower())
    q_tokens = [
        t for t in re.findall(r"[a-z0-9]+", norm_q)
        if len(t) >= 3 and t not in _RETRIEVAL_STOPWORDS
    ]
    if not q_tokens:
        q_tokens = [t for t in re.findall(r"[a-z0-9]+", norm_q) if len(t) >= 3]
    card_words = set(re.findall(r"[a-z0-9]+", normalized_card))
    score = 0.0
    for token in q_tokens:
        if token in card_words:
            score += 1.0
        elif len(token) >= 5 and any(
            len(w) >= 5 and (w.startswith(token[:5]) or token.startswith(w[:5]))
            for w in card_words
        ):
            score += 0.75
    return score


class MultiLevelSearchResult:
    """Üç seviyeli hibrit aramanın zenginleştirilmiş sonuç nesnesi."""

    def __init__(
        self,
        level: int,  # 1: Belge Anlam Kartı, 2: Bölüm Anlam Kartı, 3: Orijinal Parça
        doc_id: int,
        score: float,
        title: str,
        content: str,
        file_path: str,
        file_name: str,
        section_id: Optional[str] = None,
        chunk_id: Optional[int] = None,
        page_number: Optional[int] = None,
        metadata: Optional[dict[str, Any]] = None,
        version_id: Optional[int] = None,
        sha256: Optional[str] = None,
        duplicate_locations: Optional[list[dict[str, Any]]] = None,
    ) -> None:
        self.level = level
        self.doc_id = doc_id
        self.score = score
        self.title = title
        self.content = content
        self.file_path = file_path
        self.file_name = file_name
        self.section_id = section_id
        self.chunk_id = chunk_id
        self.page_number = page_number
        self.metadata = dict(metadata) if metadata else {}
        eff_vid = version_id if version_id is not None else self.metadata.get("version_id")
        self.version_id: Optional[int] = int(eff_vid) if eff_vid is not None else None
        if self.version_id is not None and self.metadata.get("version_id") is None:
            self.metadata["version_id"] = self.version_id
        eff_sha = sha256 if sha256 is not None else self.metadata.get("sha256")
        self.sha256: Optional[str] = str(eff_sha) if eff_sha else None
        if self.sha256 and not self.metadata.get("sha256"):
            self.metadata["sha256"] = self.sha256
        eff_dups = duplicate_locations if duplicate_locations is not None else self.metadata.get("duplicate_locations")
        self.duplicate_locations: list[dict[str, Any]] = list(eff_dups) if eff_dups else []

    def to_dict(self) -> dict[str, Any]:
        out = {
            "level": self.level,
            "doc_id": self.doc_id,
            "version_id": self.version_id,
            "score": round(self.score, 6),
            "title": self.title,
            "content": self.content,
            "file_path": self.file_path,
            "file_name": self.file_name,
            "section_id": self.section_id,
            "chunk_id": self.chunk_id,
            "page_number": self.page_number,
            "metadata": self.metadata,
        }
        if self.sha256:
            out["sha256"] = self.sha256
        if self.duplicate_locations:
            out["duplicate_locations"] = list(self.duplicate_locations)
        return out


class RetrievalService:
    """Faz 4 — Üç Seviyeli Hibrit Arama ve Çeşitlilik Motoru."""

    def __init__(
        self,
        catalog: CatalogModel,
        ollama: OllamaModel,
        rrf_k: int = 60,
        vector_store: Optional[VectorStoreService] = None,
    ) -> None:
        self.catalog = catalog
        self.ollama = ollama
        self.rrf_k = rrf_k
        self.vector_store = vector_store
        self.last_retrieval_status: dict[str, Any] = {
            "mode": "uninitialized",
            "dense_used": False,
            "fts_used": False,
            "fallback_reason": None,
            "warning_message": None,
            "query_model": None,
            "index_model": None,
            "index_dim": None,
        }

    def _align_query_vector(
        self,
        query: str,
        query_vector: list[float],
        expected_dim: Optional[int],
    ) -> list[float]:
        """Sorgu vektörünü hedefteki kayıtlı 512d hash boyutuyla uyumlu tutar (karma dense modeller hariç)."""
        if not expected_dim or len(query_vector) == expected_dim:
            return query_vector
        if expected_dim == self.ollama.vector_dim and not self.ollama.is_embeddinggemma2_model(
            getattr(self.ollama, "embedding_model", "")
        ):
            return self.ollama.embed_text(query, use_remote_if_available=False)
        return query_vector

    def _detect_stored_dim(self, rows: list[dict[str, Any]]) -> Optional[int]:
        for r in rows:
            raw = r.get("embedding_json")
            if raw:
                try:
                    vec = json.loads(raw)
                    if isinstance(vec, list) and vec:
                        return len(vec)
                except Exception:
                    continue
        return None

    def _detect_stored_models(self, rows: list[dict[str, Any]]) -> set[str]:
        found: set[str] = set()
        for r in rows:
            mdl = r.get("embedding_model")
            if mdl and str(mdl).strip() and str(mdl).strip() != "stored":
                found.add(str(mdl).strip())
        return found

    def _infer_query_model(self, query_vector: list[float], query_model: Optional[str] = None) -> str:
        if query_model and str(query_model).strip():
            return str(query_model).strip()
        last_used = getattr(self.ollama, "last_embed_model_used", None)
        if last_used and str(last_used).strip():
            return str(last_used).strip()
        if len(query_vector) == getattr(self.ollama, "vector_dim", 512):
            return f"deterministic-hash-{len(query_vector)}"
        return str(getattr(self.ollama, "embedding_model", "embeddinggemma"))

    def _resolve_live_query_digest(self, q_mdl: str) -> Optional[str]:
        if str(q_mdl or "").startswith("deterministic-hash-"):
            return None
        digest = getattr(self.ollama, "last_embed_model_digest", None)
        if not digest and hasattr(self.ollama, "get_live_embedding_digest"):
            digest = self.ollama.get_live_embedding_digest()
        return str(digest).strip() if digest and str(digest).strip() else None

    def _check_qdrant_compatibility(
        self,
        query: str,
        query_vector: list[float],
        query_model: Optional[str] = None,
    ) -> tuple[bool, list[float], dict[str, Any]]:
        q_mdl = self._infer_query_model(query_vector, query_model)
        q_is_hash = q_mdl.startswith("deterministic-hash-")
        q_digest = self._resolve_live_query_digest(q_mdl)
        cat_digest = (
            self.catalog.get_recorded_embedding_digest()
            if hasattr(self.catalog, "get_recorded_embedding_digest")
            else None
        )
        status: dict[str, Any] = {
            "backend": "qdrant",
            "compatible": False,
            "dense_used": False,
            "fallback_reason": None,
            "warning_message": None,
            "query_model": q_mdl,
            "query_digest": q_digest,
            "index_model": None,
            "index_digest": None,
            "catalog_digest": cat_digest,
            "expected_digest": None,
            "index_dim": None,
        }
        if self.vector_store is not None and getattr(self.vector_store, "is_warming_up", lambda: False)():
            self.vector_store.ensure_ready()
        if self.vector_store is None or not self.vector_store.enabled or not self.vector_store.collection_exists():
            return False, query_vector, status
        if self.vector_store.total_points() <= 0:
            return False, query_vector, status

        col_dim = self.vector_store.collection_dim()
        col_model = self.vector_store.collection_embedding_model()
        col_digest = (
            self.vector_store.collection_model_digest()
            if hasattr(self.vector_store, "collection_model_digest")
            else None
        )
        expected_model = getattr(self.vector_store, "expected_embedding_model", None)
        expected_digest = (
            getattr(self.vector_store, "expected_model_digest", None)
            or getattr(self.ollama, "expected_model_digest", None)
        )
        status["index_dim"] = col_dim
        status["index_model"] = col_model
        status["index_digest"] = col_digest
        status["expected_digest"] = expected_digest

        if not col_dim:
            return False, query_vector, status

        hash_dim = getattr(self.ollama, "vector_dim", 512)
        col_is_hash = (col_dim == hash_dim) and (
            col_model is None or col_model.startswith("deterministic-hash-")
        )
        if col_is_hash:
            if OllamaModel.is_embeddinggemma2_model(getattr(self.ollama, "embedding_model", "")) or (
                expected_model and OllamaModel.is_embeddinggemma2_model(str(expected_model))
            ):
                status["fallback_reason"] = "embedding_model_mismatch"
                status["warning_message"] = (
                    f"Aktif profil '{self.ollama.embedding_model}' için Qdrant indeksi eski 512d hash formatında; "
                    "yoğun vektör araması devre dışı bırakıldı, FTS5/sözcük araması kullanıldı."
                )
                return False, query_vector, status
            aligned_q = self._align_query_vector(query, query_vector, col_dim)
            status["compatible"] = True
            status["dense_used"] = False
            return True, aligned_q, status

        # Hedef koleksiyon yoğun (dense) vektör koleksiyonudur.
        if q_is_hash:
            status["fallback_reason"] = "embedding_model_offline_fts_fallback"
            status["warning_message"] = (
                f"Yerel embedding modeli ({self.ollama.embedding_model}) çevrimdışı; "
                "yoğun vektör araması yerine FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        if col_model:
            if not OllamaModel.embedding_models_match(col_model, q_mdl):
                status["fallback_reason"] = "embedding_model_mismatch"
                status["warning_message"] = (
                    f"Embedding modeli Qdrant indeksiyle uyuşmuyor (sorgu='{q_mdl}', indeks='{col_model}'); "
                    "yoğun vektör araması devre dışı bırakıldı, FTS5/sözcük araması kullanıldı."
                )
                return False, query_vector, status
            if expected_model and not OllamaModel.embedding_models_match(col_model, expected_model):
                status["fallback_reason"] = "embedding_model_mismatch"
                status["warning_message"] = (
                    f"Beklenen profil modeli '{expected_model}', Qdrant koleksiyonu '{col_model}' ile uyuşmuyor; "
                    "yoğun vektör araması devre dışı bırakıldı, FTS5/sözcük araması kullanıldı."
                )
                return False, query_vector, status
        elif OllamaModel.is_embeddinggemma2_model(q_mdl) or OllamaModel.is_embeddinggemma2_model(
            getattr(self.ollama, "embedding_model", "")
        ):
            status["fallback_reason"] = "embedding_model_mismatch"
            status["warning_message"] = (
                "Etiketsiz Qdrant koleksiyonu EmbeddingGemma 2 ile doğrulanamadı; "
                "yoğun vektör araması devre dışı bırakıldı, FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        if len(query_vector) != col_dim:
            status["fallback_reason"] = "embedding_model_mismatch"
            status["warning_message"] = (
                f"Sorgu vektör boyutu ({len(query_vector)}) indeks boyutu ({col_dim}) ile uyuşmuyor; "
                "FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        # Aynı model etiketi altında ağırlık (digest) değişimi kontrolü
        digest_sources: list[tuple[str, str]] = []
        if expected_digest:
            digest_sources.append(("profil", str(expected_digest).strip()))
        if col_digest:
            digest_sources.append(("qdrant", str(col_digest).strip()))
        if cat_digest:
            digest_sources.append(("sqlite", str(cat_digest).strip()))
        if q_digest:
            digest_sources.append(("canlı_model", str(q_digest).strip()))
        unique_digests = {val for _, val in digest_sources if val}
        if len(unique_digests) > 1:
            detail = ", ".join(f"{src}={val[:16]}..." for src, val in digest_sources)
            status["fallback_reason"] = "embedding_model_digest_mismatch"
            status["warning_message"] = (
                f"Embedding modeli ({q_mdl}) aynı etikette olsa da model ağırlık özeti (digest) uyuşmuyor "
                f"({detail}); yoğun vektör araması devre dışı bırakıldı, FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        status["compatible"] = True
        status["dense_used"] = True
        return True, query_vector, status

    def _check_sqlite_compatibility(
        self,
        query: str,
        query_vector: list[float],
        rows: list[dict[str, Any]],
        query_model: Optional[str] = None,
    ) -> tuple[bool, list[float], dict[str, Any]]:
        q_mdl = self._infer_query_model(query_vector, query_model)
        q_is_hash = q_mdl.startswith("deterministic-hash-")
        q_digest = self._resolve_live_query_digest(q_mdl)
        cat_digest = (
            self.catalog.get_recorded_embedding_digest()
            if hasattr(self.catalog, "get_recorded_embedding_digest")
            else None
        )
        expected_digest = (
            getattr(self.vector_store, "expected_model_digest", None)
            or getattr(self.ollama, "expected_model_digest", None)
        )
        stored_dim = self._detect_stored_dim(rows)
        stored_models = self._detect_stored_models(rows)
        status: dict[str, Any] = {
            "backend": "sqlite",
            "compatible": False,
            "dense_used": False,
            "fallback_reason": None,
            "warning_message": None,
            "query_model": q_mdl,
            "query_digest": q_digest,
            "index_model": sorted(stored_models)[0] if len(stored_models) == 1 else (
                f"mixed:{','.join(sorted(stored_models))}" if stored_models else None
            ),
            "catalog_digest": cat_digest,
            "expected_digest": expected_digest,
            "index_dim": stored_dim,
        }
        if not rows or not stored_dim:
            return False, query_vector, status

        if len(stored_models) > 1:
            normalized_set = {OllamaModel.normalize_embedding_model_name(m) for m in stored_models}
            if len(normalized_set) > 1:
                status["fallback_reason"] = "embedding_model_mismatch"
                status["warning_message"] = (
                    f"Katalog vektörlerinde birden fazla model tespit edildi ({sorted(stored_models)}); "
                    "yalnızca FTS5/sözcük araması kullanıldı."
                )
                return False, query_vector, status

        stored_mdl = next(iter(stored_models), None)
        hash_dim = getattr(self.ollama, "vector_dim", 512)
        stored_is_hash = (stored_dim == hash_dim) and (
            stored_mdl is None or stored_mdl.startswith("deterministic-hash-")
        )
        if stored_is_hash:
            if OllamaModel.is_embeddinggemma2_model(getattr(self.ollama, "embedding_model", "")):
                status["fallback_reason"] = "embedding_model_mismatch"
                status["warning_message"] = (
                    f"Aktif profil '{self.ollama.embedding_model}' için SQLite vektörleri eski 512d hash formatında; "
                    "FTS5/sözcük araması kullanıldı."
                )
                return False, query_vector, status
            aligned_q = self._align_query_vector(query, query_vector, stored_dim)
            status["compatible"] = True
            status["dense_used"] = False
            return True, aligned_q, status

        if q_is_hash:
            status["fallback_reason"] = "embedding_model_offline_fts_fallback"
            status["warning_message"] = (
                f"Yerel embedding modeli ({self.ollama.embedding_model}) çevrimdışı; "
                "yoğun vektör araması yerine FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        if stored_mdl and not OllamaModel.embedding_models_match(stored_mdl, q_mdl):
            status["fallback_reason"] = "embedding_model_mismatch"
            status["warning_message"] = (
                f"Embedding modeli SQLite indeksiyle uyuşmuyor (sorgu='{q_mdl}', indeks='{stored_mdl}'); "
                "FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        if stored_mdl is None and OllamaModel.is_embeddinggemma2_model(q_mdl):
            status["fallback_reason"] = "embedding_model_mismatch"
            status["warning_message"] = (
                "Etiketsiz SQLite vektörleri EmbeddingGemma 2 ile doğrulanamadı; "
                "FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        if len(query_vector) != stored_dim:
            status["fallback_reason"] = "embedding_model_mismatch"
            status["warning_message"] = (
                f"Sorgu vektör boyutu ({len(query_vector)}) SQLite vektör boyutu ({stored_dim}) ile uyuşmuyor; "
                "FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        digest_sources_sql: list[tuple[str, str]] = []
        if expected_digest:
            digest_sources_sql.append(("profil", str(expected_digest).strip()))
        if cat_digest:
            digest_sources_sql.append(("sqlite", str(cat_digest).strip()))
        if q_digest:
            digest_sources_sql.append(("canlı_model", str(q_digest).strip()))
        unique_sql_digests = {val for _, val in digest_sources_sql if val}
        if len(unique_sql_digests) > 1:
            detail = ", ".join(f"{src}={val[:16]}..." for src, val in digest_sources_sql)
            status["fallback_reason"] = "embedding_model_digest_mismatch"
            status["warning_message"] = (
                f"Embedding modeli ({q_mdl}) aynı etikette olsa da model ağırlık özeti (digest) SQLite indeksiyle uyuşmuyor "
                f"({detail}); yoğun vektör araması devre dışı bırakıldı, FTS5/sözcük araması kullanıldı."
            )
            return False, query_vector, status

        status["compatible"] = True
        status["dense_used"] = True
        return True, query_vector, status

    def _vector_search_supports_exclusions(self) -> bool:
        fn = getattr(self.vector_store, "search", None)
        if fn is None:
            return False
        try:
            sig = inspect.signature(fn)
            return (
                "exclude_doc_versions" in sig.parameters
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            )
        except (TypeError, ValueError):
            return False

    def search_qdrant_searchable_hits(
        self,
        query_vector: list[float],
        *,
        level: int,
        limit: int,
        min_score: float = 0.0,
        doc_ids: Optional[list[int]] = None,
    ) -> list[dict[str, Any]]:
        """Yayımlanmamış veya henüz temizlenmemiş sürümlerin Qdrant limitini doldurup eski sürümü itmesini engeller."""
        if self.vector_store is None or not getattr(self.vector_store, "enabled", False):
            return []
        target_limit = max(1, int(limit))
        supports_excl = self._vector_search_supports_exclusions()
        excluded: set[tuple[int, int]] = set()
        if hasattr(self.catalog, "get_qdrant_excluded_doc_versions"):
            try:
                excluded.update(self.catalog.get_qdrant_excluded_doc_versions(limit=64))
            except Exception:
                pass

        fetch_limit = min(400, target_limit)
        collected: list[dict[str, Any]] = []
        seen_keys: set[tuple[int, int, int]] = set()

        for _ in range(4):
            kwargs: dict[str, Any] = {
                "level": int(level),
                "limit": fetch_limit,
                "min_score": float(min_score),
            }
            if doc_ids:
                kwargs["doc_ids"] = doc_ids
            if supports_excl and excluded:
                kwargs["exclude_doc_versions"] = sorted(excluded)[:128]
            raw_hits = self.vector_store.search(query_vector, **kwargs)
            if not raw_hits:
                break

            hit_doc_ids = [int(h.get("doc_id") or 0) for h in raw_hits]
            if hasattr(self.catalog, "get_searchable_document_version_map"):
                ver_map = self.catalog.get_searchable_document_version_map(hit_doc_ids)

                def _is_searchable(hit: dict[str, Any]) -> bool:
                    return ver_map.get(int(hit.get("doc_id") or 0)) == int(hit.get("version_id") or 0)
            elif hasattr(self.catalog, "get_active_document_version_map"):
                ver_map = self.catalog.get_active_document_version_map(hit_doc_ids)

                def _is_searchable(hit: dict[str, Any]) -> bool:
                    return (not ver_map) or ver_map.get(int(hit.get("doc_id") or 0)) == int(hit.get("version_id") or 0)
            else:
                def _is_searchable(hit: dict[str, Any]) -> bool:
                    return True

            newly_rejected: set[tuple[int, int]] = set()
            for h in raw_hits:
                did = int(h.get("doc_id") or 0)
                vid = int(h.get("version_id") or 0)
                if not _is_searchable(h):
                    newly_rejected.add((did, vid))
                    continue
                key = (did, vid, int(h.get("record_id") or 0))
                if key not in seen_keys:
                    seen_keys.add(key)
                    collected.append(h)

            if len(collected) >= target_limit:
                break
            if len(raw_hits) < fetch_limit:
                break
            if not newly_rejected:
                break
            excluded.update(newly_rejected)
            if fetch_limit >= 400:
                break
            fetch_limit = min(400, max(fetch_limit * 2, target_limit * 4))

        return collected[:target_limit]

    def search_multi_level(
        self,
        query: str,
        top_k: int = 10,
        level_weights: Optional[dict[int, float]] = None,
        max_per_document: int = 3,
        include_level1: bool = True,
        include_level2: bool = True,
        include_level3: bool = True,
    ) -> list[MultiLevelSearchResult]:
        """Üç seviyede paralel arama yapar ve RRF + belge çeşitliliği uygulayarak döndürür."""
        if not query or not query.strip():
            return []

        weights = level_weights or {1: 1.0, 2: 1.2, 3: 1.5}
        priority_ctx = (
            self.ollama.interactive_query_priority()
            if hasattr(self.ollama, "interactive_query_priority")
            else None
        )
        if priority_ctx is not None:
            with priority_ctx:
                if self.ollama.is_embeddinggemma2_model(getattr(self.ollama, "embedding_model", "")):
                    query_vector = self.ollama.embed_text(query, input_role="query")
                else:
                    query_vector = self.ollama.embed_text(query)
        else:
            if self.ollama.is_embeddinggemma2_model(getattr(self.ollama, "embedding_model", "")):
                query_vector = self.ollama.embed_text(query, input_role="query")
            else:
                query_vector = self.ollama.embed_text(query)
        query_model = self._infer_query_model(query_vector)

        status_snapshot: dict[str, Any] = {
            "mode": "fts_lexical_only",
            "dense_used": False,
            "fts_used": bool(include_level3),
            "fallback_reason": None,
            "warning_message": None,
            "query_model": query_model,
            "index_model": None,
            "index_dim": None,
        }
        q_ok, aligned_q_top, q_stat = self._check_qdrant_compatibility(query, query_vector, query_model=query_model)
        q_compat_tuple = (q_ok, aligned_q_top, q_stat)
        if q_stat.get("index_dim") is not None or q_stat.get("fallback_reason"):
            status_snapshot["index_model"] = q_stat.get("index_model")
            status_snapshot["index_dim"] = q_stat.get("index_dim")
            status_snapshot["fallback_reason"] = q_stat.get("fallback_reason")
            status_snapshot["warning_message"] = q_stat.get("warning_message")
            if q_ok:
                status_snapshot["dense_used"] = bool(q_stat.get("dense_used"))
                status_snapshot["mode"] = "dense_qdrant_hybrid" if q_stat.get("dense_used") else "hash_qdrant_hybrid"
            elif q_stat.get("fallback_reason") == "embedding_model_offline_fts_fallback":
                status_snapshot["mode"] = "fts_offline_fallback"
            elif q_stat.get("fallback_reason"):
                status_snapshot["mode"] = "fts_model_mismatch_fallback"

        candidate_scores: dict[str, float] = {}
        candidate_items: dict[str, MultiLevelSearchResult] = {}

        # 1. Seviye: Belge Anlam Kartları (document_profiles)
        if include_level1:
            l1_results = self._search_level1_document_profiles(
                query, query_vector, limit=top_k * 2, query_model=query_model, q_compat=q_compat_tuple
            )
            self._fuse_level_results(
                results=l1_results,
                level=1,
                weight=weights.get(1, 1.0),
                candidate_scores=candidate_scores,
                candidate_items=candidate_items,
            )

        # 2. Seviye: Bölüm Anlam Kartları (section_profiles)
        if include_level2:
            l2_results = self._search_level2_section_profiles(
                query, query_vector, limit=top_k * 2, query_model=query_model, q_compat=q_compat_tuple
            )
            self._fuse_level_results(
                results=l2_results,
                level=2,
                weight=weights.get(2, 1.2),
                candidate_scores=candidate_scores,
                candidate_items=candidate_items,
            )

        # 3. Seviye: Orijinal Parçalar (chunks) FTS5 + Vektör Hibrit
        if include_level3:
            l3_results = self._search_level3_chunks(
                query,
                query_vector,
                limit=top_k * 3,
                query_model=query_model,
                status_out=status_snapshot,
                q_compat=q_compat_tuple,
            )
            self._fuse_level_results(
                results=l3_results,
                level=3,
                weight=weights.get(3, 1.5),
                candidate_scores=candidate_scores,
                candidate_items=candidate_items,
            )

        self.last_retrieval_status = status_snapshot

        return self._rank_multi_level_candidates(query, candidate_scores, candidate_items, top_k, max_per_document)

    def _resolve_candidate_sha256_map(self, items: Any) -> dict[int, str]:
        sha_map: dict[int, str] = {}
        missing_dids: set[int] = set()
        for item in items:
            did = int(getattr(item, "doc_id", 0) or 0)
            if not did:
                continue
            direct_sha = getattr(item, "sha256", None) or (getattr(item, "metadata", None) or {}).get("sha256")
            if direct_sha:
                sha_map[did] = str(direct_sha)
            elif did not in sha_map:
                missing_dids.add(did)
        if not missing_dids or self.catalog is None:
            return sha_map
        conn = getattr(self.catalog, "_conn", None)
        if conn is not None:
            try:
                ordered = sorted(missing_dids)
                ph = ",".join("?" for _ in ordered)
                rows = conn.execute(
                    f"""
                    SELECT d.id AS doc_id, d.sha256 AS doc_sha256, v.sha256 AS ver_sha256
                    FROM documents d
                    LEFT JOIN document_versions v
                      ON v.doc_id = d.id
                     AND (
                         (d.searchable_version_id IS NOT NULL AND v.id = d.searchable_version_id)
                         OR (d.searchable_version_id IS NULL AND v.is_active = 1)
                     )
                    WHERE d.id IN ({ph})
                    """,
                    tuple(ordered),
                ).fetchall()
                for r in rows:
                    s_val = r["ver_sha256"] or r["doc_sha256"]
                    if s_val:
                        sha_map[int(r["doc_id"])] = str(s_val)
                return sha_map
            except Exception:
                pass
        get_doc = getattr(self.catalog, "get_document_by_id", None)
        if callable(get_doc):
            for did in missing_dids:
                try:
                    d_row = get_doc(did)
                    if isinstance(d_row, dict) and d_row.get("sha256"):
                        sha_map[did] = str(d_row["sha256"])
                except Exception:
                    pass
        return sha_map

    def _rank_multi_level_candidates(
        self,
        query: str,
        candidate_scores: dict[str, float],
        candidate_items: dict[str, MultiLevelSearchResult],
        top_k: int,
        max_per_document: int,
    ) -> list[MultiLevelSearchResult]:
        documents: dict[int, tuple[str, list[str]]] = {}
        for item in candidate_items.values():
            _, excerpts = documents.setdefault(item.doc_id, (item.file_name, []))
            if item.level == 3 and item.content:
                excerpts.append(item.content)
        boosts = document_reference_boosts(query, documents)
        sha_map = self._resolve_candidate_sha256_map(candidate_items.values())
        for item in candidate_items.values():
            s_val = sha_map.get(item.doc_id)
            if s_val:
                item.sha256 = s_val
                item.metadata["sha256"] = s_val

        q_case = _extract_case_person_and_context(query or "")
        target_person = str(q_case.get("person") or "").strip()
        is_lawsuit_q = _is_lawsuit_query_text(query or "")
        is_hr_q = _is_person_hr_query_text(query or "")
        is_inv_q = _is_invoice_hakedis_query_text(query or "")
        org_phrases = _extract_multiword_org_phrases(query or "")

        adjusted_scores: list[tuple[str, float]] = []
        for key, score in candidate_scores.items():
            item = candidate_items[key]
            if target_person:
                dp = _extract_davalar_person_from_path(item.file_path or "")
                if dp and not _names_match_folded(target_person, dp):
                    continue
            eff = score + boosts.get(item.doc_id, 0.0)
            rel_fp = _narrow_archive_rel_path(item.file_path or "")
            fn_fp_f = _fold_tr(f"{item.file_name} {rel_fp}")
            txt_f = _fold_tr(item.content or "")
            if (is_lawsuit_q or is_hr_q or is_inv_q) and _is_geotech_or_indirect_report(fn_fp_f, txt_f):
                eff *= 0.2
            if org_phrases:
                blob_f = f"{fn_fp_f} {txt_f}"
                if any(_text_matches_org_phrase(blob_f, phr) for phr in org_phrases):
                    eff += 0.035
                elif any(any(tok in blob_f for tok in phr) for phr in org_phrases):
                    eff *= 0.25
            adjusted_scores.append((key, eff))

        ranked_candidates = sorted(
            adjusted_scores,
            key=lambda item: item[1],
            reverse=True,
        )

        # Belge Çeşitliliği & SHA-256 Tekilleştirme (Diversity / Clumping Önleme)
        filtered_results: list[MultiLevelSearchResult] = []
        doc_counts: dict[str, int] = {}
        canonical_doc_by_key: dict[str, int] = {}
        canonical_items_by_key: dict[str, list[MultiLevelSearchResult]] = {}

        for item_key, score in ranked_candidates:
            item = candidate_items[item_key]
            sha_val = sha_map.get(item.doc_id)
            dedup_key = f"sha:{sha_val}" if sha_val else f"doc:{item.doc_id}"
            canonical_did = canonical_doc_by_key.get(dedup_key)

            if canonical_did is not None and item.doc_id != canonical_did:
                dup_loc = {
                    "doc_id": item.doc_id,
                    "file_name": item.file_name,
                    "file_path": item.file_path,
                    "folder": _extract_folder_path(item.file_path or "", tail_parts=4),
                }
                for can_item in canonical_items_by_key.get(dedup_key, ()):
                    known_ids = {d.get("doc_id") for d in can_item.duplicate_locations if isinstance(d, dict)}
                    if item.doc_id not in known_ids:
                        can_item.duplicate_locations.append(dup_loc)
                        can_item.metadata["duplicate_locations"] = list(can_item.duplicate_locations)
                continue

            current_count = doc_counts.get(dedup_key, 0)
            if current_count < max_per_document:
                if len(filtered_results) >= top_k:
                    continue
                if canonical_did is None:
                    canonical_doc_by_key[dedup_key] = item.doc_id
                item.score = score
                filtered_results.append(item)
                canonical_items_by_key.setdefault(dedup_key, []).append(item)
                doc_counts[dedup_key] = current_count + 1

        return filtered_results

    def _fuse_level_results(
        self,
        results: list[MultiLevelSearchResult],
        level: int,
        weight: float,
        candidate_scores: dict[str, float],
        candidate_items: dict[str, MultiLevelSearchResult],
    ) -> None:
        """Sonuçları seviye ağırlıklı RRF skoru ile havuza ekler."""
        for rank, res in enumerate(results, start=1):
            key = f"L{level}_{res.doc_id}_{res.section_id or ''}_{res.chunk_id or ''}"
            rrf_score = weight * (1.0 / (self.rrf_k + rank))
            candidate_scores[key] = candidate_scores.get(key, 0.0) + rrf_score
            if key not in candidate_items:
                candidate_items[key] = res

    def _search_level1_document_profiles(
        self,
        query: str,
        query_vector: list[float],
        limit: int = 10,
        query_model: Optional[str] = None,
        q_compat: Optional[tuple[bool, list[float], dict[str, Any]]] = None,
    ) -> list[MultiLevelSearchResult]:
        """Seviye 1: Belge Anlam Kartlarında Lexical + Qdrant/Kayıtlı Vektör araması."""
        qdrant_scores: dict[int, float] = {}
        if self.vector_store is not None and getattr(self.vector_store, "is_warming_up", lambda: False)():
            self.vector_store.ensure_ready()
        has_qdrant = (
            self.vector_store is not None
            and self.vector_store.enabled
            and self.vector_store.total_points() > 0
            and self.vector_store.count_level_points(1) > 0
        )
        use_qdrant = False
        q_blocked_reason: Optional[str] = None
        aligned_q: list[float] = list(query_vector)
        if has_qdrant:
            if q_compat is not None:
                q_ok, aligned_q, q_stat = q_compat[0], list(q_compat[1]), q_compat[2]
            else:
                q_ok, aligned_q, q_stat = self._check_qdrant_compatibility(query, query_vector, query_model=query_model)
            q_blocked_reason = q_stat.get("fallback_reason")
            if q_ok:
                use_qdrant = True
                raw_q_hits = self.search_qdrant_searchable_hits(
                    aligned_q,
                    level=1,
                    limit=min(400, limit * 4),
                )
                for qh in raw_q_hits:
                    qdrant_scores[int(qh["record_id"])] = max(0.0, float(qh["score"]))
        rows = self.catalog.get_profile_candidates(1, query, qdrant_scores, limit=limit * 4, small_fallback=not use_qdrant)
        if not rows:
            return []
        use_sqlite_vec = False
        if not use_qdrant and not q_blocked_reason:
            s_ok, aligned_q, _ = self._check_sqlite_compatibility(
                query, query_vector, rows, query_model=query_model
            )
            use_sqlite_vec = s_ok

        scored: list[tuple[float, dict[str, Any], dict[str, Any]]] = []

        for row in rows:
            pid = int(row["id"])
            file_path = str(row["file_path"])
            file_name = str(row["file_name"])
            key_entities = json.loads(row.get("key_entities_json") or "[]")
            related_codes = json.loads(row.get("related_project_codes_json") or "[]")
            subject = str(row.get("subject") or "")
            purpose = str(row.get("purpose") or "")
            scope = str(row.get("scope") or "")
            overall_summary = str(row.get("overall_summary") or "")

            full_card_text = (
                f"{file_name} {subject} {purpose} {scope} {overall_summary} "
                f"{' '.join(str(x) for x in key_entities)} {' '.join(str(x) for x in related_codes)}"
            )
            normalized_card = normalize_turkish(full_card_text.lower())

            lexical_score = _count_card_token_matches(query, normalized_card)

            if use_qdrant:
                vec_score = qdrant_scores.get(pid, 0.0)
                vec_source = "qdrant"
            elif use_sqlite_vec:
                vec_score = 0.0
                emb_raw = row.get("embedding_json")
                if emb_raw:
                    try:
                        card_vec = json.loads(emb_raw)
                        vec_score = max(0.0, self.ollama.cosine_similarity(aligned_q, card_vec))
                    except Exception:
                        vec_score = 0.0
                vec_source = "sqlite"
            else:
                vec_score = 0.0
                vec_source = "lexical"

            combined = (0.5 * lexical_score) + (1.5 * vec_score)
            scored.append((
                combined,
                row,
                {
                    "file_path": file_path,
                    "file_name": file_name,
                    "subject": subject,
                    "scope": scope,
                    "overall_summary": overall_summary,
                    "key_entities": key_entities,
                    "related_project_codes": related_codes,
                    "vec_score": round(vec_score, 4),
                    "lexical_score": round(lexical_score, 2),
                    "vector_source": vec_source,
                },
            ))

        scored.sort(key=lambda x: x[0], reverse=True)
        results: list[MultiLevelSearchResult] = []
        for rank_score, row, extra in scored[:limit]:
            pid = int(row["id"])
            results.append(
                MultiLevelSearchResult(
                    level=1,
                    doc_id=int(row["doc_id"]),
                    score=rank_score,
                    title=f"[Belge Kartı] {extra['subject'] or extra['file_name']}",
                    content=f"Konu: {extra['subject']} | Kapsam: {extra['scope']} | Özet: {extra['overall_summary']}",
                    file_path=extra["file_path"],
                    file_name=extra["file_name"],
                    metadata={
                        "document_type": str(row.get("document_type") or ""),
                        "key_entities": extra["key_entities"],
                        "related_project_codes": extra["related_project_codes"],
                        "profile_id": pid,
                        "version_id": int(row["version_id"]),
                        "analysis_state": row.get("analysis_state"),
                        "vector_score": extra["vec_score"],
                        "lexical_score": extra["lexical_score"],
                        "vector_source": extra["vector_source"],
                        "source_trace_url": f"/api/archive/trace/1/{pid}",
                    },
                )
            )
        return results

    def _search_level2_section_profiles(
        self,
        query: str,
        query_vector: list[float],
        limit: int = 15,
        query_model: Optional[str] = None,
        q_compat: Optional[tuple[bool, list[float], dict[str, Any]]] = None,
    ) -> list[MultiLevelSearchResult]:
        """Seviye 2: Bölüm Anlam Kartlarında Lexical + Qdrant/Kayıtlı Vektör araması."""
        qdrant_scores: dict[int, float] = {}
        if self.vector_store is not None and getattr(self.vector_store, "is_warming_up", lambda: False)():
            self.vector_store.ensure_ready()
        has_qdrant = (
            self.vector_store is not None
            and self.vector_store.enabled
            and self.vector_store.total_points() > 0
            and self.vector_store.count_level_points(2) > 0
        )
        use_qdrant = False
        q_blocked_reason: Optional[str] = None
        if has_qdrant:
            if q_compat is not None:
                q_ok, aligned_q, q_stat = q_compat[0], list(q_compat[1]), q_compat[2]
            else:
                q_ok, aligned_q, q_stat = self._check_qdrant_compatibility(query, query_vector, query_model=query_model)
            q_blocked_reason = q_stat.get("fallback_reason")
            if q_ok:
                use_qdrant = True
                raw_q_hits = self.search_qdrant_searchable_hits(
                    aligned_q,
                    level=2,
                    limit=min(400, limit * 4),
                )
                for qh in raw_q_hits:
                    qdrant_scores[int(qh["record_id"])] = max(0.0, float(qh["score"]))
        rows = self.catalog.get_profile_candidates(2, query, qdrant_scores, limit=limit * 4, small_fallback=not use_qdrant)
        if not rows:
            return []
        use_sqlite_vec = False
        aligned_q: list[float] = list(query_vector)
        if not use_qdrant and not q_blocked_reason:
            s_ok, aligned_q, _ = self._check_sqlite_compatibility(
                query, query_vector, rows, query_model=query_model
            )
            use_sqlite_vec = s_ok

        scored: list[tuple[float, dict[str, Any], dict[str, Any]]] = []

        for row in rows:
            pid = int(row["id"])
            file_path = str(row["file_path"])
            file_name = str(row["file_name"])
            sec_title = str(row.get("section_title") or "")
            sec_path = str(row.get("section_path") or "")
            summary = str(row.get("summary") or "")
            key_concepts = json.loads(row.get("key_concepts_json") or "[]")
            key_amounts = json.loads(row.get("key_amounts_json") or "[]")
            key_dates = json.loads(row.get("key_dates_json") or "[]")

            card_text = (
                f"{sec_title} {sec_path} {summary} "
                f"{' '.join(str(x) for x in key_concepts)} "
                f"{' '.join(str(x) for x in key_amounts)} "
                f"{' '.join(str(x) for x in key_dates)}"
            )
            normalized_card = normalize_turkish(card_text.lower())

            lexical_score = _count_card_token_matches(query, normalized_card)

            if use_qdrant:
                vec_score = qdrant_scores.get(pid, 0.0)
                vec_source = "qdrant"
            elif use_sqlite_vec:
                vec_score = 0.0
                emb_raw = row.get("embedding_json")
                if emb_raw:
                    try:
                        card_vec = json.loads(emb_raw)
                        vec_score = max(0.0, self.ollama.cosine_similarity(aligned_q, card_vec))
                    except Exception:
                        vec_score = 0.0
                vec_source = "sqlite"
            else:
                vec_score = 0.0
                vec_source = "lexical"

            combined = (0.6 * lexical_score) + (1.4 * vec_score)
            scored.append((
                combined,
                row,
                {
                    "file_path": file_path,
                    "file_name": file_name,
                    "section_title": sec_title,
                    "section_path": sec_path,
                    "summary": summary,
                    "key_concepts": key_concepts,
                    "key_amounts": key_amounts,
                    "key_dates": key_dates,
                    "vec_score": round(vec_score, 4),
                    "lexical_score": round(lexical_score, 2),
                    "vector_source": vec_source,
                },
            ))

        scored.sort(key=lambda x: x[0], reverse=True)
        results: list[MultiLevelSearchResult] = []
        for rank_score, row, extra in scored[:limit]:
            pid = int(row["id"])
            results.append(
                MultiLevelSearchResult(
                    level=2,
                    doc_id=int(row["doc_id"]),
                    score=rank_score,
                    title=f"[Bölüm Kartı] {extra['section_title'] or extra['section_path']}",
                    content=(
                        f"Özet: {extra['summary']}\n"
                        f"Kavramlar: {', '.join(str(x) for x in extra['key_concepts'])}\n"
                        f"Tutarlar/Tarihler: {', '.join(str(x) for x in (extra['key_amounts'] + extra['key_dates']))}"
                    ),
                    file_path=extra["file_path"],
                    file_name=extra["file_name"],
                    section_id=str(row.get("section_id") or ""),
                    page_number=int(row.get("page_start") or 1),
                    metadata={
                        "key_concepts": extra["key_concepts"],
                        "key_amounts": extra["key_amounts"],
                        "key_dates": extra["key_dates"],
                        "section_path": extra["section_path"],
                        "profile_id": pid,
                        "version_id": int(row["version_id"]),
                        "analysis_state": row.get("analysis_state"),
                        "vector_score": extra["vec_score"],
                        "lexical_score": extra["lexical_score"],
                        "vector_source": extra["vector_source"],
                        "source_trace_url": f"/api/archive/trace/2/{pid}",
                    },
                )
            )
        return results

    def _search_level3_chunks(
        self,
        query: str,
        query_vector: list[float],
        limit: int = 20,
        query_model: Optional[str] = None,
        status_out: Optional[dict[str, Any]] = None,
        q_compat: Optional[tuple[bool, list[float], dict[str, Any]]] = None,
    ) -> list[MultiLevelSearchResult]:
        """Seviye 3: Ham Metin Parçaları (FTS5 + Qdrant/SQLite Vektör Hibrit RRF)."""
        fts_hits = self.catalog.search_fts5(query, top_k=limit)

        vector_candidates: list[tuple[float, dict[str, Any]]] = []
        if self.vector_store is not None and getattr(self.vector_store, "is_warming_up", lambda: False)():
            self.vector_store.ensure_ready()
        has_qdrant = (
            self.vector_store is not None
            and self.vector_store.enabled
            and self.vector_store.total_points() > 0
            and self.vector_store.count_level_points(3) > 0
        )
        use_qdrant = False
        q_blocked_reason: Optional[str] = None
        searchable_sql = (
            self.catalog._searchable_version_sql("d", "c")
            if hasattr(self.catalog, "_searchable_version_sql")
            else "c.version_id IN (SELECT id FROM document_versions WHERE is_active=1)"
        )

        if has_qdrant:
            if q_compat is not None:
                q_ok, aligned_q, q_stat = q_compat[0], list(q_compat[1]), q_compat[2]
            else:
                q_ok, aligned_q, q_stat = self._check_qdrant_compatibility(query, query_vector, query_model=query_model)
            q_blocked_reason = q_stat.get("fallback_reason")
            if status_out is not None and not status_out.get("fallback_reason") and q_stat.get("fallback_reason"):
                status_out["fallback_reason"] = q_stat.get("fallback_reason")
                status_out["warning_message"] = q_stat.get("warning_message")
                status_out["index_model"] = status_out.get("index_model") or q_stat.get("index_model")
                status_out["index_dim"] = status_out.get("index_dim") or q_stat.get("index_dim")
                status_out["mode"] = (
                    "fts_offline_fallback"
                    if q_stat.get("fallback_reason") == "embedding_model_offline_fts_fallback"
                    else "fts_model_mismatch_fallback"
                )
            if q_ok:
                use_qdrant = True
                filtered_hits = self.search_qdrant_searchable_hits(
                    aligned_q,
                    level=3,
                    limit=max(limit * 3, limit),
                    min_score=0.16,
                )
                if filtered_hits:
                    chunk_ids = [int(h["record_id"]) for h in filtered_hits]
                    placeholders = ",".join("?" for _ in chunk_ids)
                    c_rows = self.catalog._conn.execute(
                        f"""
                        SELECT c.id AS chunk_id, c.doc_id, c.version_id, c.chunk_index, c.text,
                               c.page_number, c.section_title, c.section_id,
                               d.file_path, d.file_name
                        FROM chunks c
                        JOIN documents d ON c.doc_id = d.id
                        WHERE c.id IN ({placeholders}) AND d.is_deleted = 0
                          AND {searchable_sql}
                        """,
                        tuple(chunk_ids),
                    ).fetchall()
                    by_id = {int(r["chunk_id"]): dict(r) for r in c_rows}
                    for qh in filtered_hits:
                        cid = int(qh["record_id"])
                        if cid in by_id:
                            vector_candidates.append((float(qh["score"]), by_id[cid]))
        elif not has_qdrant and not q_blocked_reason:
            # Offline fallback is bounded. For large catalogs FTS remains available;
            # Qdrant is required for archive-wide semantic retrieval.
            all_chunks = [dict(r) for r in self.catalog._conn.execute(f"""
                SELECT c.*, c.id AS chunk_id, d.file_path, d.file_name FROM chunks c
                JOIN documents d ON d.id=c.doc_id
                WHERE d.is_deleted=0 AND {searchable_sql} LIMIT 513
            """).fetchall()]
            if len(all_chunks) > 512:
                all_chunks = []
            s_ok, aligned_q, s_stat = self._check_sqlite_compatibility(
                query, query_vector, all_chunks, query_model=query_model
            )
            if status_out is not None:
                if s_stat.get("index_dim") is not None:
                    status_out["index_model"] = status_out.get("index_model") or s_stat.get("index_model")
                    status_out["index_dim"] = status_out.get("index_dim") or s_stat.get("index_dim")
                if s_ok:
                    status_out["dense_used"] = bool(s_stat.get("dense_used"))
                    status_out["mode"] = "dense_sqlite_hybrid" if s_stat.get("dense_used") else "hash_sqlite_hybrid"
                elif s_stat.get("fallback_reason"):
                    status_out["fallback_reason"] = s_stat.get("fallback_reason")
                    status_out["warning_message"] = s_stat.get("warning_message")
                    status_out["mode"] = (
                        "fts_offline_fallback"
                        if s_stat.get("fallback_reason") == "embedding_model_offline_fts_fallback"
                        else "fts_model_mismatch_fallback"
                    )
            if s_ok:
                for r in all_chunks:
                    emb_raw = r.get("embedding_json")
                    if not emb_raw:
                        continue
                    vec = json.loads(emb_raw)
                    sim = self.ollama.cosine_similarity(aligned_q, vec)
                    if sim >= 0.16:
                        vector_candidates.append((sim, r))
                vector_candidates.sort(key=lambda x: x[0], reverse=True)

        combined_scores: dict[int, float] = {}
        chunk_info_map: dict[int, dict[str, Any]] = {}

        for rank, hit in enumerate(fts_hits, start=1):
            cid = hit.chunk_id
            combined_scores[cid] = combined_scores.get(cid, 0.0) + (1.0 / (self.rrf_k + rank))
            chunk_info_map[cid] = {
                "doc_id": hit.doc_id,
                "version_id": hit.version_id,
                "file_path": hit.file_path,
                "file_name": hit.file_name,
                "chunk_id": hit.chunk_id,
                "chunk_index": hit.chunk_index,
                "text": hit.snippet,
                "page_number": hit.page_number,
                "section_title": hit.section_title,
                "section_id": hit.section_id,
                "vector_score": 0.0,
                "fts_matched": True,
                "vector_source": "fts5",
            }

        for rank, (sim, r) in enumerate(vector_candidates[:limit], start=1):
            cid = int(r["chunk_id"])
            combined_scores[cid] = combined_scores.get(cid, 0.0) + (1.0 / (self.rrf_k + rank))
            if cid not in chunk_info_map:
                chunk_info_map[cid] = {
                    "doc_id": int(r["doc_id"]),
                    "version_id": int(r["version_id"]) if r.get("version_id") is not None else None,
                    "file_path": str(r["file_path"]),
                    "file_name": str(r["file_name"]),
                    "chunk_id": cid,
                    "chunk_index": int(r["chunk_index"]) if r.get("chunk_index") is not None else None,
                    "text": str(r["text"])[:1500],
                    "page_number": r["page_number"],
                    "section_title": r["section_title"],
                    "section_id": r.get("section_id"),
                    "vector_score": round(float(sim), 4),
                    "fts_matched": False,
                    "vector_source": "qdrant" if use_qdrant else "sqlite",
                }
            else:
                chunk_info_map[cid]["vector_score"] = round(float(sim), 4)
                chunk_info_map[cid]["text"] = str(r["text"])[:1500]
                if r.get("version_id") is not None and chunk_info_map[cid].get("version_id") is None:
                    chunk_info_map[cid]["version_id"] = int(r["version_id"])
                if r.get("section_id"):
                    chunk_info_map[cid]["section_id"] = r.get("section_id")
                if r.get("chunk_index") is not None:
                    chunk_info_map[cid]["chunk_index"] = int(r["chunk_index"])
                chunk_info_map[cid]["vector_source"] = "fts5+" + ("qdrant" if use_qdrant else "sqlite")

        if combined_scores:
            import re as _re
            from services.research_service import _QUERY_STOPWORDS as _STOP

            raw_q_tokens = _re.findall(r"[a-z0-9]{2,}", normalize_turkish(query.lower()))
            q_tokens = list(dict.fromkeys(t for t in raw_q_tokens if t not in _STOP and (t.isdigit() or len(t) >= 3)))
            if q_tokens:
                cand_matches: dict[int, set[str]] = {}
                title_matches: dict[int, set[str]] = {}
                df: dict[str, int] = {t: 0 for t in q_tokens}
                for cid, info in chunk_info_map.items():
                    sec_title_norm = normalize_turkish(str(info.get("section_title") or "").lower())
                    body_norm = normalize_turkish(f"{info.get('file_name', '')} {sec_title_norm} {info.get('text', '')}".lower())
                    sec_words = set(_re.findall(r"[a-z0-9]+", sec_title_norm))
                    body_words = set(_re.findall(r"[a-z0-9]+", body_norm))
                    matched: set[str] = set()
                    t_matched: set[str] = set()
                    for t in q_tokens:
                        if t.isdigit():
                            if _re.search(rf"(?<![0-9]){_re.escape(t)}(?![0-9])", body_norm):
                                matched.add(t)
                            if _re.search(rf"(?<![0-9]){_re.escape(t)}(?![0-9])", sec_title_norm):
                                t_matched.add(t)
                        else:
                            if (t in body_words) or (len(t) >= 5 and any(w.startswith(t[:5]) for w in body_words)):
                                matched.add(t)
                            if (t in sec_words) or (len(t) >= 5 and any(w.startswith(t[:5]) for w in sec_words)):
                                t_matched.add(t)
                    cand_matches[cid] = matched
                    title_matches[cid] = t_matched
                    for t in matched:
                        df[t] += 1

                n_cand = max(1, len(chunk_info_map))
                tok_w = {t: 1.0 + max(0.0, (n_cand - df[t]) / n_cand) for t in q_tokens}
                total_w = max(1.0, sum(tok_w.values()))
                for cid in list(combined_scores.keys()):
                    cov_w = sum(tok_w[t] for t in cand_matches.get(cid, set())) / total_w
                    tit_w = sum(tok_w[t] for t in title_matches.get(cid, set())) / total_w
                    vec_sc = float(chunk_info_map[cid].get("vector_score") or 0.0)
                    combined_scores[cid] += (0.008 * cov_w) + (0.009 * tit_w) + (0.002 * vec_sc)

        if combined_scores:
            is_lawsuit_l3 = _is_lawsuit_query_text(query or "")
            is_hr_l3 = _is_person_hr_query_text(query or "")
            is_inv_l3 = _is_invoice_hakedis_query_text(query or "")
            org_phrases_l3 = _extract_multiword_org_phrases(query or "")
            for cid in list(combined_scores.keys()):
                info = chunk_info_map[cid]
                if _is_hq_address_only_site_mismatch(
                    {"file_name": info["file_name"], "file_path": info["file_path"], "text": info["text"]},
                    [],
                    query_norm=query,
                ):
                    combined_scores.pop(cid, None)
                    continue
                rel_fp_l3 = _narrow_archive_rel_path(str(info.get("file_path") or ""))
                fn_fp_f = _fold_tr(f"{info.get('file_name', '')} {rel_fp_l3}")
                txt_f = _fold_tr(str(info.get("text") or ""))
                if (is_lawsuit_l3 or is_hr_l3 or is_inv_l3) and _is_geotech_or_indirect_report(fn_fp_f, txt_f):
                    combined_scores[cid] *= 0.2
                if org_phrases_l3:
                    blob_f = f"{fn_fp_f} {txt_f}"
                    if any(_text_matches_org_phrase(blob_f, phr) for phr in org_phrases_l3):
                        combined_scores[cid] += 0.035
                    elif any(any(tok in blob_f for tok in phr) for phr in org_phrases_l3):
                        combined_scores[cid] *= 0.25

        sorted_chunks = sorted(combined_scores.items(), key=lambda x: x[1], reverse=True)

        results: list[MultiLevelSearchResult] = []
        for cid, score in sorted_chunks[:limit]:
            info = chunk_info_map[cid]
            results.append(
                MultiLevelSearchResult(
                    level=3,
                    doc_id=info["doc_id"],
                    score=score,
                    title=f"[Orijinal Parça] {info['file_name']} #{info['chunk_id']}",
                    content=info["text"],
                    file_path=info["file_path"],
                    file_name=info["file_name"],
                    section_id=info.get("section_id"),
                    chunk_id=info["chunk_id"],
                    page_number=info["page_number"],
                    metadata={
                        "version_id": info.get("version_id"),
                        "section_title": info["section_title"],
                        "chunk_index": info.get("chunk_index"),
                        "vector_score": info["vector_score"],
                        "fts_matched": info["fts_matched"],
                        "vector_source": info["vector_source"],
                    },
                )
            )
        return results
