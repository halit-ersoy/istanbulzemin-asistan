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

import json
import re
from typing import Any, Optional

from models.catalog_model import CatalogModel, normalize_turkish
from models.ollama_model import OllamaModel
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
        self.metadata = metadata or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "doc_id": self.doc_id,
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

    def _align_query_vector(
        self,
        query: str,
        query_vector: list[float],
        expected_dim: Optional[int],
    ) -> list[float]:
        """Sorgu vektörünü hedefteki kayıtlı vektör boyutuyla (ör. eski 512d hash vs 768d embeddinggemma) uyumlu tutar."""
        if not expected_dim or len(query_vector) == expected_dim:
            return query_vector
        if expected_dim == self.ollama.vector_dim:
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
        query_vector = self.ollama.embed_text(query)

        candidate_scores: dict[str, float] = {}
        candidate_items: dict[str, MultiLevelSearchResult] = {}

        # 1. Seviye: Belge Anlam Kartları (document_profiles)
        if include_level1:
            l1_results = self._search_level1_document_profiles(query, query_vector, limit=top_k * 2)
            self._fuse_level_results(
                results=l1_results,
                level=1,
                weight=weights.get(1, 1.0),
                candidate_scores=candidate_scores,
                candidate_items=candidate_items,
            )

        # 2. Seviye: Bölüm Anlam Kartları (section_profiles)
        if include_level2:
            l2_results = self._search_level2_section_profiles(query, query_vector, limit=top_k * 2)
            self._fuse_level_results(
                results=l2_results,
                level=2,
                weight=weights.get(2, 1.2),
                candidate_scores=candidate_scores,
                candidate_items=candidate_items,
            )

        # 3. Seviye: Orijinal Parçalar (chunks) FTS5 + Vektör Hibrit
        if include_level3:
            l3_results = self._search_level3_chunks(query, query_vector, limit=top_k * 3)
            self._fuse_level_results(
                results=l3_results,
                level=3,
                weight=weights.get(3, 1.5),
                candidate_scores=candidate_scores,
                candidate_items=candidate_items,
            )

        ranked_candidates = sorted(
            candidate_scores.items(),
            key=lambda item: item[1],
            reverse=True,
        )

        # Belge Çeşitliliği (Diversity / Clumping Önleme)
        filtered_results: list[MultiLevelSearchResult] = []
        doc_counts: dict[int, int] = {}

        for item_key, score in ranked_candidates:
            item = candidate_items[item_key]
            current_count = doc_counts.get(item.doc_id, 0)

            if current_count < max_per_document:
                item.score = score
                filtered_results.append(item)
                doc_counts[item.doc_id] = current_count + 1

            if len(filtered_results) >= top_k:
                break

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
    ) -> list[MultiLevelSearchResult]:
        """Seviye 1: Belge Anlam Kartlarında Lexical + Qdrant/Kayıtlı Vektör araması."""
        qdrant_scores: dict[int, float] = {}
        use_qdrant = (
            self.vector_store is not None
            and self.vector_store.enabled
            and self.vector_store.count_level_points(1) > 0
        )
        if use_qdrant:
            col_dim = self.vector_store.collection_dim()
            aligned_q = self._align_query_vector(query, query_vector, col_dim)
            for qh in self.vector_store.search(aligned_q, level=1, limit=min(400, limit * 4)):
                qdrant_scores[int(qh["record_id"])] = max(0.0, float(qh["score"]))
        rows = self.catalog.get_profile_candidates(1, query, qdrant_scores, limit=limit * 4, small_fallback=not use_qdrant)
        if not rows:
            return []
        if not use_qdrant:
            aligned_q = self._align_query_vector(query, query_vector, self._detect_stored_dim(rows))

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
            else:
                vec_score = 0.0
                emb_raw = row.get("embedding_json")
                if emb_raw:
                    try:
                        card_vec = json.loads(emb_raw)
                        vec_score = max(0.0, self.ollama.cosine_similarity(aligned_q, card_vec))
                    except Exception:
                        vec_score = 0.0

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
                    "vector_source": "qdrant" if use_qdrant else "sqlite",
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
    ) -> list[MultiLevelSearchResult]:
        """Seviye 2: Bölüm Anlam Kartlarında Lexical + Qdrant/Kayıtlı Vektör araması."""
        qdrant_scores: dict[int, float] = {}
        use_qdrant = (
            self.vector_store is not None
            and self.vector_store.enabled
            and self.vector_store.count_level_points(2) > 0
        )
        if use_qdrant:
            col_dim = self.vector_store.collection_dim()
            aligned_q = self._align_query_vector(query, query_vector, col_dim)
            for qh in self.vector_store.search(aligned_q, level=2, limit=min(400, limit * 4)):
                qdrant_scores[int(qh["record_id"])] = max(0.0, float(qh["score"]))
        rows = self.catalog.get_profile_candidates(2, query, qdrant_scores, limit=limit * 4, small_fallback=not use_qdrant)
        if not rows:
            return []
        if not use_qdrant:
            aligned_q = self._align_query_vector(query, query_vector, self._detect_stored_dim(rows))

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
            else:
                vec_score = 0.0
                emb_raw = row.get("embedding_json")
                if emb_raw:
                    try:
                        card_vec = json.loads(emb_raw)
                        vec_score = max(0.0, self.ollama.cosine_similarity(aligned_q, card_vec))
                    except Exception:
                        vec_score = 0.0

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
                    "vector_source": "qdrant" if use_qdrant else "sqlite",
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
    ) -> list[MultiLevelSearchResult]:
        """Seviye 3: Ham Metin Parçaları (FTS5 + Qdrant/SQLite Vektör Hibrit RRF)."""
        fts_hits = self.catalog.search_fts5(query, top_k=limit)

        vector_candidates: list[tuple[float, dict[str, Any]]] = []
        use_qdrant = (
            self.vector_store is not None
            and self.vector_store.enabled
            and self.vector_store.count_level_points(3) > 0
        )

        if use_qdrant:
            col_dim = self.vector_store.collection_dim()
            aligned_q = self._align_query_vector(query, query_vector, col_dim)
            q_hits = self.vector_store.search(aligned_q, level=3, limit=limit, min_score=0.16)
            if q_hits:
                chunk_ids = [int(h["record_id"]) for h in q_hits]
                placeholders = ",".join("?" for _ in chunk_ids)
                c_rows = self.catalog._conn.execute(
                    f"""
                    SELECT c.id AS chunk_id, c.doc_id, c.chunk_index, c.text,
                           c.page_number, c.section_title, c.section_id,
                           d.file_path, d.file_name
                    FROM chunks c
                    JOIN documents d ON c.doc_id = d.id
                    WHERE c.id IN ({placeholders}) AND d.is_deleted = 0
                      AND c.version_id IN (SELECT id FROM document_versions WHERE is_active=1)
                    """,
                    tuple(chunk_ids),
                ).fetchall()
                by_id = {int(r["chunk_id"]): dict(r) for r in c_rows}
                for qh in q_hits:
                    cid = int(qh["record_id"])
                    if cid in by_id:
                        vector_candidates.append((float(qh["score"]), by_id[cid]))
        else:
            # Offline fallback is bounded. For large catalogs FTS remains available;
            # Qdrant is required for archive-wide semantic retrieval.
            all_chunks = [dict(r) for r in self.catalog._conn.execute("""
                SELECT c.*, c.id AS chunk_id, d.file_path, d.file_name FROM chunks c
                JOIN documents d ON d.id=c.doc_id JOIN document_versions v ON v.id=c.version_id
                WHERE d.is_deleted=0 AND v.is_active=1 LIMIT 513
            """).fetchall()]
            if len(all_chunks) > 512:
                all_chunks = []
            aligned_q = self._align_query_vector(query, query_vector, self._detect_stored_dim(all_chunks))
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
                        "section_title": info["section_title"],
                        "chunk_index": info.get("chunk_index"),
                        "vector_score": info["vector_score"],
                        "fts_matched": info["fts_matched"],
                        "vector_source": info["vector_source"],
                    },
                )
            )
        return results
