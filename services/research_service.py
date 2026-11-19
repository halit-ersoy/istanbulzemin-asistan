"""İstanbulzemin AI — Sınırlandırılmış Akıllı Araştırma Motoru (Faz 5 Research Agent).

Özellikler:
1. Sınırlandırılmış Araştırma Döngüsü (Bounded Execution):
   - max_steps: En fazla 5 adımda tamamlanır, sonsuz döngü riski yoktur.
   - Her adımın hedefi, bulguları ve kaynakları kayıt altındadır.
2. Stratejiye Özgü Yürütme:
   - EXACT_DOCUMENT: Doğrudan belge ve sürüm tespiti, dosya yolu ve meta bilgiler
   - SECTION_DEEP_READ: İlgili bölümü bulma, üst-alt bağlamı genişleterek okuma
   - DOCUMENT_SUMMARY: Belgenin tüm Seviye 2 bölüm kartlarını hiyerarşik sırayla sentezleme
   - MULTI_DOCUMENT_COMPARE: 2+ belgeyi yan yana getirip matrisel karşılaştırma
   - STRUCTURED_ANALYTICS: Tablo ve hücreleri tespit edip analitik hazırlık yapma
   - ENTITY_RELATION: Varlığın (kişi/kurum) ilişkili olduğu belgeleri tespit etme
3. Şeffaf Belirsizlik (Abstention):
   - Eksik veya bulunamayan veriler `unresolved_questions` listesinde açıkça belirtilir.
4. Kaynak Doğrulama:
   - Her iddia dosya adı, sayfa numarası ve bölüm koduyla desteklenir.
"""

from __future__ import annotations

import time
from typing import Any, Optional

from models.catalog_model import CatalogModel, normalize_turkish
from models.ollama_model import OllamaModel
from models.provider_model import ProviderModel
from models.schemas import (
    ConfidentialityLevel,
    ResearchPlan,
    ResearchResult,
    ResearchStepResult,
    ResearchStrategy,
    SecurityPolicy,
)
from services.analytics_service import AnalyticsService
from services.relation_service import RelationService
from services.response_contract import finalize_contract_fields
from services.retrieval_service import MultiLevelSearchResult, RetrievalService

_QUERY_STOPWORDS = {
    "ile", "icin", "olan", "veya", "gibi", "neler", "nelerdir", "nedir",
    "kim", "kimdir", "kime", "kimi", "kimin", "bana", "bize",
    "bilgisi", "bilgileri", "bilgilerini", "ver", "verir", "verin", "misin", "musun",
    "nasil", "kac", "hangi", "bu", "bir", "iki", "hakkinda", "ilgili",
    "ozetle", "karsilastir", "bul", "getir", "goster", "acikla", "anlat", "listele",
}


class ResearchService:
    """Faz 5 — Sınırlandırılmış Araştırma ve Sentez Motoru (Research Agent)."""

    def __init__(
        self,
        catalog: CatalogModel,
        retrieval_service: RetrievalService,
        ollama: OllamaModel,
        provider: Optional[ProviderModel] = None,
        analytics_service: Optional[AnalyticsService] = None,
        relation_service: Optional[RelationService] = None,
    ) -> None:
        self.catalog = catalog
        self.retrieval = retrieval_service
        self.ollama = ollama
        self.provider = provider or ProviderModel(SecurityPolicy())
        self.analytics = analytics_service or AnalyticsService(catalog)
        self.relations = relation_service or RelationService(catalog)

    def execute_research(self, plan: ResearchPlan, prefer_cloud: Optional[bool] = None) -> ResearchResult:
        """Soru yönlendirme planını yürütür ve kaynaklı araştırma sonucunu döner."""
        if prefer_cloud is not None:
            plan.prefer_cloud = prefer_cloud
        start_t = time.perf_counter()
        steps_executed: list[ResearchStepResult] = []
        sources_cited: list[dict[str, Any]] = []
        unresolved: list[str] = []
        calculations: list[dict[str, Any]] = []

        strategy = plan.strategy
        # These prototype strategies have a fixed two-stage workflow. Refuse
        # insufficient budgets before retrieval instead of overrunning silently.
        two_step = {
            ResearchStrategy.EXACT_DOCUMENT,
            ResearchStrategy.DOCUMENT_SUMMARY,
            ResearchStrategy.MULTI_DOCUMENT_COMPARE,
            ResearchStrategy.STRUCTURED_ANALYTICS,
        }
        if plan.max_steps < (2 if strategy in two_step else 1):
            budget_msg = "Bu araştırma için adım bütçesi yetersiz; işlem başlatılmadı."
            budget_warn = "Araştırma adım sınırı artırılmalı."
            contract = finalize_contract_fields(
                mode=f"research:{strategy.value}",
                knowledge_type="archive",
                answer_text=budget_msg,
                citations=[],
                catalog=self.catalog,
                warnings=[budget_warn],
                abstained=True,
                verified=False,
                missing_evidence=True,
                budget_exceeded=True,
            )
            return ResearchResult(
                query=plan.query,
                strategy=strategy,
                plan=plan,
                final_synthesis=budget_msg,
                unresolved_questions=[budget_warn],
                is_budget_exceeded=True,
                status=contract["status"],
                coverage=contract["coverage"],
                calculations=contract["calculations"],
                warnings=contract["warnings"],
                file_exports=contract["file_exports"],
            )

        if strategy == ResearchStrategy.EXACT_DOCUMENT:
            final_text = self._execute_exact_document(plan, steps_executed, sources_cited, unresolved)
        elif strategy == ResearchStrategy.DOCUMENT_SUMMARY:
            final_text = self._execute_document_summary(plan, steps_executed, sources_cited, unresolved)
        elif strategy == ResearchStrategy.MULTI_DOCUMENT_COMPARE:
            final_text = self._execute_multi_doc_compare(plan, steps_executed, sources_cited, unresolved)
        elif strategy == ResearchStrategy.SECTION_DEEP_READ:
            final_text = self._execute_section_deep_read(plan, steps_executed, sources_cited, unresolved)
        elif strategy == ResearchStrategy.STRUCTURED_ANALYTICS:
            final_text = self._execute_structured_analytics(
                plan, steps_executed, sources_cited, unresolved, calculations=calculations
            )
        elif strategy == ResearchStrategy.ENTITY_RELATION:
            final_text = self._execute_entity_relation(plan, steps_executed, sources_cited, unresolved)
        else:
            final_text = self._execute_hybrid_general(plan, steps_executed, sources_cited, unresolved)

        elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
        is_budget_exceeded = len(steps_executed) > plan.max_steps
        missing_ev = not bool(sources_cited)
        low_unres = " ".join(unresolved).lower()
        needs_clarification = any(
            kw in low_unres for kw in ("belirtin", "seçin", "secin", "seçimi", "secimi", "eşleşti", "eslesti")
        )
        is_fallback = any("extractive_fallback" in (s.action or "").lower() for s in steps_executed)
        abstained = missing_ev and bool(unresolved)

        contract = finalize_contract_fields(
            mode=f"research:{strategy.value}",
            knowledge_type="archive",
            answer_text=final_text,
            citations=sources_cited,
            catalog=self.catalog,
            calculations=calculations,
            warnings=unresolved,
            abstained=abstained,
            verified=(not unresolved and not missing_ev and not is_fallback),
            missing_evidence=missing_ev,
            needs_clarification=needs_clarification,
            is_fallback=is_fallback,
            budget_exceeded=is_budget_exceeded,
            evidence_char_count=len(final_text or ""),
        )

        return ResearchResult(
            query=plan.query,
            strategy=strategy,
            plan=plan,
            steps_executed=steps_executed,
            final_synthesis=final_text,
            sources_cited=contract["citations"],
            unresolved_questions=unresolved,
            execution_time_ms=elapsed_ms,
            total_steps=len(steps_executed),
            is_budget_exceeded=is_budget_exceeded,
            status=contract["status"],
            coverage=contract["coverage"],
            calculations=contract["calculations"],
            warnings=contract["warnings"],
            file_exports=contract["file_exports"],
        )

    def _collect_doc_confidentialities(
        self,
        doc_ids: list[int],
    ) -> dict[int, ConfidentialityLevel]:
        conf_map: dict[int, ConfidentialityLevel] = {}
        for doc_id in doc_ids:
            if doc_id in conf_map:
                continue
            doc_row = self.catalog.get_document_by_id(doc_id)
            if doc_row:
                try:
                    conf_map[doc_id] = ConfidentialityLevel(doc_row["confidentiality"])
                except ValueError:
                    conf_map[doc_id] = ConfidentialityLevel.INTERNAL
            else:
                conf_map[doc_id] = ConfidentialityLevel.INTERNAL
        return conf_map

    def _has_grounded_evidence(
        self,
        query: str,
        plan: ResearchPlan,
        hits: list[MultiLevelSearchResult],
    ) -> bool:
        """Arama sonuçlarının sorguyla gerçekten kanıtlanabilir bağı olup olmadığını denetler."""
        if not hits:
            return False

        effective_q = " ".join(plan.ai_search_queries) if plan.ai_analysis_used and plan.ai_search_queries else query
        norm_q = normalize_turkish(effective_q.lower())
        q_tokens = [
            tok for tok in norm_q.replace("-", " ").split()
            if len(tok) >= 3 and tok not in _QUERY_STOPWORDS
        ]

        max_vec = 0.0
        any_lexical_or_fts = False
        any_token_overlap = False
        uses_dense_qdrant = False

        vs = getattr(self.retrieval, "vector_store", None)
        if vs is not None and vs.enabled:
            col_dim = vs.collection_dim()
            if col_dim and col_dim != self.ollama.vector_dim:
                uses_dense_qdrant = True

        for h in hits[:5]:
            meta = h.metadata or {}
            if meta.get("fts_matched") or float(meta.get("lexical_score") or 0.0) > 0.0:
                any_lexical_or_fts = True
            vec_score = float(meta.get("vector_score") or 0.0)
            if vec_score > max_vec:
                max_vec = vec_score
            if "qdrant" in str(meta.get("vector_source") or "") and vs is not None:
                col_dim = vs.collection_dim()
                if col_dim and col_dim != self.ollama.vector_dim:
                    uses_dense_qdrant = True

            haystack = normalize_turkish(f"{h.file_name} {h.title} {h.content}".lower())
            if any(tok in haystack for tok in q_tokens):
                any_token_overlap = True

        if plan.target_documents and plan.strategy != ResearchStrategy.MULTI_DOCUMENT_COMPARE:
            code_matched = any(
                normalize_turkish(code.lower()) in normalize_turkish(f"{h.file_name} {h.title} {h.content}".lower())
                for code in plan.target_documents
                for h in hits[:5]
            )
            if not code_matched:
                return False

        if any_lexical_or_fts or any_token_overlap:
            return True
        if uses_dense_qdrant:
            return max_vec >= 0.35
        return max_vec >= 0.16 or len(hits) > 0

    @staticmethod
    def _effective_search_queries(plan: ResearchPlan) -> list[str]:
        """1. Aşama AI sorguları varsa onları önceliklendirir; çoklu varlıklarda her varlığı ayrı sorgu olarak korur."""
        raw: list[str] = []
        if len(plan.target_entities) >= 2:
            raw.extend(plan.target_entities[:4])
        if plan.ai_analysis_used and plan.ai_search_queries:
            raw.extend(plan.ai_search_queries[:6])
        if plan.target_entities and plan.ai_analysis_used and len(plan.target_entities) == 1:
            raw.append(plan.target_entities[0])
        raw.append(plan.query)
        out: list[str] = []
        seen: set[str] = set()
        for q in raw:
            clean = " ".join(str(q).split()).strip()
            key = normalize_turkish(clean.lower())
            if clean and key not in seen:
                seen.add(key)
                out.append(clean)
        cap = max(3, min(6, len(plan.target_entities) + 2)) if len(plan.target_entities) >= 2 else 3
        return out[:cap]

    def _search_multi_level_fused(
        self,
        queries: list[str],
        top_k: int = 6,
        level_weights: Optional[dict[int, float]] = None,
        max_per_document: int = 3,
        balance_across_queries: bool = False,
    ) -> list[MultiLevelSearchResult]:
        """Birden fazla AI arama sorgusu üzerinden Seviye 1/2/3 sonuçlarını birleştirir."""
        if not queries:
            return []
        if len(queries) == 1:
            return self.retrieval.search_multi_level(
                query=queries[0],
                top_k=top_k,
                level_weights=level_weights,
                max_per_document=max_per_document,
            )
        fused: dict[tuple[int, int, Optional[str], Optional[int]], MultiLevelSearchResult] = {}
        scores: dict[tuple[int, int, Optional[str], Optional[int]], float] = {}
        per_query_keys: list[list[tuple[int, int, Optional[str], Optional[int]]]] = []
        for idx, q in enumerate(queries[:6]):
            weight = 1.0 if balance_across_queries else max(0.75, 1.0 - 0.12 * idx)
            q_keys: list[tuple[int, int, Optional[str], Optional[int]]] = []
            for res in self.retrieval.search_multi_level(
                query=q,
                top_k=top_k,
                level_weights=level_weights,
                max_per_document=max_per_document,
            ):
                k = (res.level, res.doc_id, res.section_id, res.chunk_id)
                sc = res.score * weight
                q_keys.append(k)
                if k not in fused:
                    fused[k] = res
                    scores[k] = sc
                else:
                    scores[k] = max(scores[k], sc) + 0.005
            per_query_keys.append(q_keys)

        out: list[MultiLevelSearchResult] = []
        doc_cnt: dict[int, int] = {}
        seen_keys: set[tuple[int, int, Optional[str], Optional[int]]] = set()

        if balance_across_queries and per_query_keys:
            max_q_len = max((len(qk) for qk in per_query_keys), default=0)
            for r_i in range(max_q_len):
                for q_keys in per_query_keys:
                    if r_i >= len(q_keys):
                        continue
                    k = q_keys[r_i]
                    if k in seen_keys:
                        continue
                    item = fused[k]
                    if doc_cnt.get(item.doc_id, 0) >= max_per_document:
                        continue
                    seen_keys.add(k)
                    item.score = scores[k]
                    out.append(item)
                    doc_cnt[item.doc_id] = doc_cnt.get(item.doc_id, 0) + 1
                    if len(out) >= top_k:
                        return out

        ranked = sorted(fused.items(), key=lambda kv: scores[kv[0]], reverse=True)
        for k, item in ranked:
            if k in seen_keys:
                continue
            if doc_cnt.get(item.doc_id, 0) >= max_per_document:
                continue
            seen_keys.add(k)
            item.score = scores[k]
            out.append(item)
            doc_cnt[item.doc_id] = doc_cnt.get(item.doc_id, 0) + 1
            if len(out) >= top_k:
                break
        return out

    def _resolve_named_documents(self, query: str) -> list[dict[str, Any]]:
        """Sorguda dosya adı veya belge başlığıyla anılan aktif belgeleri skorlayarak bulur."""
        import re

        norm_q = normalize_turkish(query.lower())
        q_words = set(re.findall(r"[a-z0-9]+", norm_q))
        generic_stem_words = {
            "belge", "belgesi", "dosya", "dosyasi", "rapor", "raporu",
            "sozlesme", "sozlesmesi", "ornek", "ornekleri", "ozet", "ozeti",
            "dokuman", "bilgi", "kayit",
        }
        docs = [
            d for d in self.catalog.get_all_documents()
            if d.get("is_indexed") == 1 and not d.get("is_deleted")
        ]
        scored: list[tuple[float, dict[str, Any]]] = []
        for doc in docs:
            file_name = str(doc.get("file_name") or "")
            stem = file_name.rsplit(".", 1)[0]
            norm_stem = normalize_turkish(stem.lower())
            stem_tokens = [
                tok for tok in re.split(r"[^a-z0-9]+", norm_stem)
                if len(tok) >= 4 and tok not in generic_stem_words
            ]
            score = 0.0
            for tok in stem_tokens:
                if tok in q_words:
                    score += 2.0
                elif tok in norm_q or (len(tok) >= 5 and any(qw.startswith(tok[:5]) or tok.startswith(qw[:5]) for qw in q_words if len(qw) >= 5)):
                    score += 1.5
            # Tireli yıl/kod kalıbı (ör. 7-2022)
            hyphen_parts = re.findall(r"[0-9a-z]+-[0-9a-z]+", norm_stem)
            for hp in hyphen_parts:
                if hp in norm_q:
                    score += 3.0
            if score > 0:
                scored.append((score, doc))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [d for _, d in scored]

    def _get_document_overview_content(self, doc_id: int, max_chunks: int = 4) -> str:
        """Kısa/parçalı belgeler için tüm parçaları, uzun belgeler için kart + önde gelen parçaları birleştirir."""
        fetch_limit = max(max_chunks, 60)
        rows = self.catalog._conn.execute(
            """
            SELECT page_number, section_title, text
            FROM chunks
            WHERE doc_id = ?
              AND version_id IN (SELECT id FROM document_versions WHERE is_active = 1)
            ORDER BY chunk_index ASC
            LIMIT ?
            """,
            (doc_id, fetch_limit),
        ).fetchall()
        all_parts = [str(r["text"]).strip() for r in rows if str(r["text"]).strip()]
        joined_all = "\n\n".join(all_parts)
        if len(rows) <= 60 and len(joined_all) <= 5500:
            return joined_all[:4500]
        parts = all_parts[:max_chunks]
        return "[Özgün kaynak metninden sınırlı örneklem]\n" + "\n\n".join(parts)[:3000]

    def _card_source_text(self, card) -> str:
        row = self.catalog._conn.execute(
            'SELECT title,content FROM sections WHERE id=? AND version_id=?',
            (card.section_db_id, card.version_id),
        ).fetchone()
        return (row['content'] or row['title']) if row else ''

    def _run_provider_synthesis(
        self,
        plan: ResearchPlan,
        evidence_blocks: list[dict[str, Any]],
        steps: list[ResearchStepResult],
        unresolved: list[str],
        task_instruction: str,
        max_blocks: int = 6,
    ) -> tuple[Optional[str], str, list[str]]:
        """Adım bütçesi izin veriyorsa ProviderModel ile kaynaklı sentez üretir."""
        if not evidence_blocks or len(steps) >= plan.max_steps:
            return None, "extractive_fallback", []

        doc_ids = [int(b.get("doc_id") or 0) for b in evidence_blocks if b.get("doc_id")]
        doc_conf = self._collect_doc_confidentialities(doc_ids)
        explicit_conf = plan.confidentiality == ConfidentialityLevel.CONFIDENTIAL

        ai_text, provider_used, sec_notes = self.provider.synthesize_research_blocks(
            question=plan.query,
            evidence_blocks=evidence_blocks,
            strategy_label=plan.strategy.value,
            doc_confidentialities=doc_conf,
            explicit_confidential=explicit_conf,
            prefer_cloud=plan.prefer_cloud,
            task_instruction=task_instruction,
            max_blocks=max_blocks,
        )

        if ai_text:
            lower_ai = normalize_turkish(ai_text.lower())
            if "dogrulanabilir bilgi bulunamadi" in lower_ai or "yeterli kanit bulunamadi" in lower_ai:
                unresolved.append("Model, verilen arşiv kanıtlarının soruyu tam doğrulamadığını bildirdi.")
            steps.append(
                ResearchStepResult(
                    step_index=len(steps) + 1,
                    action=f"Toplanan kanıtlar '{provider_used}' modeli ile kaynaklı sentezlendi.",
                    findings="; ".join(sec_notes) if sec_notes else f"{len(evidence_blocks)} kanıt bloğu sentezlendi.",
                    sources=[str(b.get("file_path") or b.get("file_name") or "") for b in evidence_blocks[:5]],
                    success=True,
                )
            )
        return ai_text, provider_used, sec_notes

    @staticmethod
    def _security_badge(plan: ResearchPlan, provider_used: str, sec_notes: list[str]) -> str:
        if provider_used != "cloud_gemini" and (plan.confidentiality == ConfidentialityLevel.CONFIDENTIAL or any("bulut" in n.lower() for n in sec_notes)):
            return f"\n\n> 🔒 *Gizlilik Koruması Aktif: Yalnızca yerel işlem (`{provider_used}`) uygulandı.*"
        return ""

    def _execute_exact_document(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
    ) -> str:
        """Kesin belge araması: Doğrudan belge kodu veya adıyla eşleşen dosyayı ve özetini bulur."""
        target_code = plan.target_documents[0] if plan.target_documents else plan.query

        doc_meta: Optional[dict[str, Any]] = None
        top_hit: Optional[MultiLevelSearchResult] = None

        if not plan.target_documents:
            named_docs = self._resolve_named_documents(plan.query)
            if named_docs:
                doc_meta = named_docs[0]

        if doc_meta is None:
            # Adım 1: Belgeyi bul
            hits = self.retrieval.search_multi_level(
                query=target_code,
                top_k=5,
                max_per_document=1,
                include_level1=True,
                include_level2=True,
                include_level3=True,
            )

            if plan.target_documents:
                exact_hits = [
                    h for h in hits
                    if target_code.lower() in h.content.lower()
                    or target_code.lower() in h.file_name.lower()
                    or any(target_code.lower() in str(v).lower() for v in h.metadata.values())
                ]
            else:
                exact_hits = hits

            if not exact_hits:
                steps.append(
                    ResearchStepResult(
                        step_index=1,
                        action=f"'{target_code}' kodlu belge katalogda arandı.",
                        findings="Belge bulunamadı.",
                        sources=[],
                        success=False,
                    )
                )
                unresolved.append(f"'{target_code}' koduna ait herhangi bir aktif arşiv belgesi bulunamadı.")
                return f"Arşivde '{target_code}' kodlu belge tespit edilemedi."

            top_hit = exact_hits[0]
            doc_meta = self.catalog.get_document_by_id(top_hit.doc_id)

        doc_id = int(doc_meta["id"]) if doc_meta else top_hit.doc_id
        file_path = doc_meta["file_path"] if doc_meta else top_hit.file_path
        file_name = doc_meta["file_name"] if doc_meta else top_hit.file_name
        hit_level = top_hit.level if top_hit else 1

        steps.append(
            ResearchStepResult(
                step_index=1,
                action=f"'{target_code}' hedef belgesi bulundu.",
                findings=f"Dosya: {file_name} (ID: {doc_id})",
                sources=[file_path],
                success=True,
            )
        )

        # Adım 2: Belgenin bölümlerini ve tam parça içeriğini çek
        sections = self.catalog.get_sections_by_doc_id(doc_id)
        doc_content = self._get_document_overview_content(doc_id, max_chunks=4)
        if not doc_content and top_hit:
            doc_content = top_hit.content

        steps.append(
            ResearchStepResult(
                step_index=2,
                action="Belge hiyerarşisi ve bölümleri incelendi.",
                findings=f"Toplam {len(sections)} bölüm tespit edildi.",
                sources=[file_path],
                success=True,
            )
        )

        sources.append({
            "doc_id": doc_id,
            "file_name": file_name,
            "file_path": file_path,
            "level": hit_level,
        })

        evidence_blocks = [{
            "doc_id": doc_id,
            "file_name": file_name,
            "file_path": file_path,
            "page_number": (top_hit.page_number if top_hit else None) or 1,
            "section_id": (top_hit.section_id if top_hit else None) or "",
            "title": top_hit.title if top_hit else file_name,
            "content": doc_content,
        }]
        ai_text, provider_used, sec_notes = self._run_provider_synthesis(
            plan=plan,
            evidence_blocks=evidence_blocks,
            steps=steps,
            unresolved=unresolved,
            task_instruction="Bulunan belgenin tarihini, taraflarını, tutar/koşullarını ve öne çıkan maddelerini belgede geçtiği şekliyle kaynak göstererek yanıtla.",
        )

        preview_text = (top_hit.content if top_hit else doc_content[:300])
        base_header = (
            f"**Belge Bulundu:** `{file_name}`\n"
            f"- **Dosya Yolu:** `{file_path}`\n"
            f"- **Belge ID:** {doc_id}\n"
            f"- **Bölüm Sayısı:** {len(sections)}\n"
            f"- **Özet/İçerik:** {preview_text}"
        )
        if ai_text:
            return f"{base_header}\n\n**Model Sentezi ({provider_used}):**\n{ai_text}{self._security_badge(plan, provider_used, sec_notes)}"
        return base_header

    def _execute_document_summary(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
    ) -> str:
        """Tam belge özeti: Belgenin tüm Seviye 2 bölüm kartlarını hiyerarşik sırayla birleştirir."""
        query_code = plan.target_documents[0] if plan.target_documents else plan.query

        doc_id: Optional[int] = None
        top_hit: Optional[MultiLevelSearchResult] = None
        if not plan.target_documents:
            named_docs = self._resolve_named_documents(plan.query)
            if named_docs:
                doc_id = int(named_docs[0]["id"])

        if doc_id is None:
            hits = self.retrieval.search_multi_level(query=query_code, top_k=3, include_level1=True)
            if not hits:
                unresolved.append(f"Özetlenecek '{query_code}' belgesi bulunamadı.")
                return "Özetlenecek belge arşivde bulunamadı."
            top_hit = hits[0]
            doc_id = top_hit.doc_id

        doc_meta = self.catalog.get_document_by_id(doc_id)
        file_name = doc_meta["file_name"] if doc_meta else f"Belge {doc_id}"
        file_path = doc_meta["file_path"] if doc_meta else str(doc_id)

        steps.append(
            ResearchStepResult(
                step_index=1,
                action=f"'{file_name}' belgesi ve meta verileri getirildi.",
                findings=f"Belge ID: {doc_id}",
                sources=[file_path],
                success=True,
            )
        )

        # Use the complete immutable source, never a model-generated card as evidence.
        version = self.catalog.get_active_document_version(doc_id)
        snapshot = self.catalog.get_extraction(version["id"]) if version else None
        if snapshot:
            canonical = str(snapshot.get("full_text") or "")
        else:
            rows = self.catalog._conn.execute(
                "SELECT text FROM chunks WHERE doc_id=? AND version_id=? ORDER BY chunk_index",
                (doc_id, version["id"] if version else -1),
            ).fetchall()
            canonical = "\n".join(str(r["text"]) for r in rows)
            unresolved.append("Tam kaynak snapshot'ı yok; kapsam kayıtlı özgün parçalarla sınırlıdır.")
        if not canonical.strip():
            unresolved.append("Özgün kaynak metni bulunamadı.")
            return "Özet üretilemedi: özgün kaynak metni bulunamadı."

        # Contiguous ranges cover every source character, including the document tail.
        # Large sources use a local extractive pass instead of silently truncating
        # evidence or making an unbounded number of model calls.
        import re
        blocks = []
        position = 0
        while position < len(canonical):
            end = min(position + 1400, len(canonical))
            if end < len(canonical):
                boundary = max(canonical.rfind("\n", position + 700, end), canonical.rfind(". ", position + 700, end))
                if boundary > position:
                    end = boundary + 1
            blocks.append({"doc_id": doc_id, "file_name": file_name, "file_path": file_path,
                           "title": f"Kaynak karakterleri {position}–{end}",
                           "section_id": f"char:{position}:{end}",
                           "char_start": position, "char_end": end,
                           "content": canonical[position:end]})
            position = end
        sources.append({"doc_id": doc_id, "file_name": file_name, "file_path": file_path,
                        "version_id": version["id"] if version else None,
                        "char_start": 0, "char_end": len(canonical)})
        steps.append(ResearchStepResult(
            step_index=len(steps) + 1, action="Özgün kaynağın tamamı sıralı aralıklarla tarandı.",
            findings=f"{len(canonical)} karakter, {len(blocks)} aralık; kaynak başı veya sonu atlanmadı.",
            sources=[file_path], success=True,
        ))
        if len(blocks) <= 6:
            ai_text, provider_used, sec_notes = self._run_provider_synthesis(
                plan, blocks, steps, unresolved,
                task_instruction="Verilen özgün kaynak metninin tamamını özetle; istisnaları ve olumsuz koşulları koru.",
                max_blocks=6,
            )
            if ai_text:
                return (f"### {file_name} — Kaynak Özeti\n\n"
                        f"Kapsam: {len(canonical)} kaynak karakterinin tamamı.\n\n{ai_text}"
                        + self._security_badge(plan, provider_used, sec_notes))
        excerpts = []
        for block in blocks:
            text = block["content"]
            sentences = [m for m in re.finditer(r'[^.!?\n]+[.!?]?', text) if m.group().strip()]
            # Always retain boundary statements plus quantitative/exception clauses.
            selected = {0, len(sentences) - 1}
            ranked = sorted(range(len(sentences)), key=lambda i: (
                bool(re.search(r'\d|ancak|hariç|değil|istisna|yasak|zorunlu|olmaz', sentences[i].group(), re.I)),
                len(sentences[i].group()),
            ), reverse=True)
            selected.update(ranked[:2])
            excerpt = " ".join(sentences[i].group().strip() for i in sorted(selected) if 0 <= i < len(sentences))
            excerpts.append(f"- **{block['title']}:** {excerpt}")
        return (f"### {file_name} — Tam Kaynak Taraması\n\n"
                f"{len(canonical)} karakterin tamamı {len(blocks)} aralıkta tarandı. "
                "Aşağıdakiler her aralıktan seçilmiş özgün alıntılardır; model sentezi değildir. "
                "Ayrıntılar kaynak görünümünden doğrulanabilir.\n\n" + "\n\n".join(excerpts))

    def _execute_multi_doc_compare(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
    ) -> str:
        """Çoklu belge karşılaştırması: Birden fazla belgeyi paralel bularak maddelerini karşılaştırır."""
        target_codes = plan.target_documents
        found_docs: list[dict[str, Any]] = []

        if target_codes:
            for code in target_codes:
                h = self.retrieval.search_multi_level(query=code, top_k=2, max_per_document=1)
                if h:
                    found_docs.append({"code": code, "hit": h[0]})
        elif len(plan.target_entities) >= 2:
            for ent in plan.target_entities[:4]:
                named_ent_docs = self._resolve_named_documents(ent)
                if named_ent_docs:
                    doc = named_ent_docs[0]
                    did = int(doc["id"])
                    overview = self._get_document_overview_content(did, max_chunks=4)
                    synthetic_hit = MultiLevelSearchResult(
                        level=1,
                        doc_id=did,
                        score=1.0,
                        title=f"[Belge] {doc['file_name']}",
                        content=overview or str(doc["file_name"]),
                        file_path=str(doc["file_path"]),
                        file_name=str(doc["file_name"]),
                        page_number=1,
                    )
                    found_docs.append({"code": ent, "hit": synthetic_hit})
                else:
                    ent_hits = self.retrieval.search_multi_level(query=ent, top_k=2, max_per_document=1)
                    if ent_hits:
                        h0 = ent_hits[0]
                        overview = self._get_document_overview_content(h0.doc_id, max_chunks=4)
                        if overview:
                            h0.content = overview
                        found_docs.append({"code": ent, "hit": h0})
        else:
            named_docs = self._resolve_named_documents(plan.query)
            if len(named_docs) >= 2:
                for doc in named_docs[:4]:
                    did = int(doc["id"])
                    overview = self._get_document_overview_content(did, max_chunks=4)
                    synthetic_hit = MultiLevelSearchResult(
                        level=1,
                        doc_id=did,
                        score=1.0,
                        title=f"[Belge] {doc['file_name']}",
                        content=overview or str(doc["file_name"]),
                        file_path=str(doc["file_path"]),
                        file_name=str(doc["file_name"]),
                        page_number=1,
                    )
                    found_docs.append({"code": str(did), "hit": synthetic_hit})
            else:
                hits = self.retrieval.search_multi_level(query=plan.query, top_k=3, max_per_document=1)
                for h in hits[:3]:
                    overview = self._get_document_overview_content(h.doc_id, max_chunks=4)
                    if overview:
                        h.content = overview
                    found_docs.append({"code": str(h.doc_id), "hit": h})

        found_docs = list({d["hit"].doc_id: d for d in found_docs}.values())

        steps.append(
            ResearchStepResult(
                step_index=1,
                action="Karşılaştırılacak hedef belgeler paralel olarak tespit edildi.",
                findings=f"Bulunan belge sayısı: {len(found_docs)}",
                sources=[d["hit"].file_path for d in found_docs],
                success=len(found_docs) >= 2,
            )
        )

        if len(found_docs) < 2:
            unresolved.append("Karşılaştırma için en az iki farklı belge tespit edilemedi.")
            return "Karşılaştırma yapmak için arşivde yeterli sayıda ilişkili belge bulunamadı."

        steps.append(
            ResearchStepResult(
                step_index=2,
                action="Belgelerin teknik ve mali parametreleri çıkarıldı.",
                findings=f"{', '.join(d['hit'].file_name for d in found_docs)} incelendi.",
                sources=[d["hit"].file_path for d in found_docs],
                success=True,
            )
        )

        evidence_blocks: list[dict[str, Any]] = []
        for d in found_docs:
            hit = d["hit"]
            sources.append({
                "doc_id": hit.doc_id,
                "file_name": hit.file_name,
                "file_path": hit.file_path,
                "page_number": hit.page_number,
                "level": hit.level,
            })
            evidence_blocks.append({
                "doc_id": hit.doc_id,
                "file_name": hit.file_name,
                "file_path": hit.file_path,
                "page_number": hit.page_number or 1,
                "section_id": hit.section_id or "",
                "title": hit.title,
                "content": hit.content,
            })

        ai_text, provider_used, sec_notes = self._run_provider_synthesis(
            plan=plan,
            evidence_blocks=evidence_blocks,
            steps=steps,
            unresolved=unresolved,
            task_instruction=(
                "Her belgenin kendi konusunu, tarihini, tutarlarını ve temel hükümlerini ayrı ayrı özetleyip "
                "belgeler arasındaki temel farkları ve ortak noktaları karşılaştır; belgelerin farklı konulara "
                "ait olması eksik kanıt değildir, eldeki belge içeriklerini karşılaştır."
            ),
        )

        lines = [
            "### ⚖️ Çoklu Belge Karşılaştırma Raporu\n",
            "| Belge Adı | Seviye / Kapsam | Önemli Parametreler ve Hükümler |",
            "| :--- | :--- | :--- |",
        ]
        for d in found_docs:
            hit = d["hit"]
            content_snippet = hit.content.replace("\n", " ")[:160]
            lines.append(f"| `{hit.file_name}` | Seviye {hit.level} | {content_snippet}... |")

        if ai_text:
            lines.append(f"\n#### Karşılaştırmalı Sentez ({provider_used})\n{ai_text}")

        return "\n".join(lines) + self._security_badge(plan, provider_used, sec_notes)

    def _expand_section_context(self, top_hit: MultiLevelSearchResult, query: str = "") -> str:
        """En yüksek skorlu hit etrafındaki komşu bölüm parçalarını birleştirerek bağlamı genişletir."""
        section_id = top_hit.section_id
        if not section_id and top_hit.chunk_id:
            row = self.catalog._conn.execute(
                "SELECT section_id FROM chunks WHERE id = ?",
                (top_hit.chunk_id,),
            ).fetchone()
            if row and row["section_id"]:
                section_id = str(row["section_id"])

        parts: list[str] = [top_hit.content] if top_hit.level == 3 else []
        if section_id:
            sec_chunks = self.catalog.get_chunks_for_section(top_hit.doc_id, section_id)
            if sec_chunks:
                center_idx: Optional[int] = None
                if top_hit.chunk_id is not None:
                    for idx, row in enumerate(sec_chunks):
                        if int(row["id"]) == int(top_hit.chunk_id):
                            center_idx = idx
                            break
                elif query:
                    q_tokens = [
                        tok for tok in normalize_turkish(query.lower()).split()
                        if len(tok) >= 3 and tok not in _QUERY_STOPWORDS
                    ]
                    best_score = -1
                    for idx, row in enumerate(sec_chunks):
                        norm_txt = normalize_turkish(str(row["text"]).lower())
                        sc = sum(1 for tok in q_tokens if tok in norm_txt)
                        if sc > best_score:
                            best_score = sc
                            center_idx = idx

                if center_idx is not None:
                    start_i = max(0, center_idx - 1)
                    end_i = min(len(sec_chunks), center_idx + 2)
                    selected_rows = sec_chunks[start_i:end_i]
                else:
                    selected_rows = sec_chunks[:3]

                for row in selected_rows:
                    txt = str(row["text"]).strip()
                    if txt and not any(txt in existing or existing in txt for existing in parts):
                        parts.append(txt)

        combined = "\n\n".join(parts)
        if len(combined) < 700:
            overview = self._get_document_overview_content(top_hit.doc_id, max_chunks=8)
            if len(overview) > len(combined):
                return overview[:4200]
        if not parts:
            parts.append(self._get_document_overview_content(top_hit.doc_id))

        return "\n\n".join(parts)[:3800]

    def _execute_section_deep_read(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
    ) -> str:
        """Bölüm araması ve genişletilmiş okuma: Belirli bir konuyu en detaylı bölümünden kaynaklı açıklar."""
        queries = self._effective_search_queries(plan)
        multi_ent = len(plan.target_entities) >= 2
        hits = self._search_multi_level_fused(
            queries=queries,
            top_k=max(6, min(8, len(plan.target_entities) * 3)) if multi_ent else 6,
            level_weights={1: 0.5, 2: 1.4, 3: 1.5},
            max_per_document=2 if multi_ent else 3,
            balance_across_queries=multi_ent,
        )

        if not hits or not self._has_grounded_evidence(plan.query, plan, hits):
            steps.append(
                ResearchStepResult(
                    step_index=1,
                    action="Konuyla ilgili Seviye 2/3 bölümler arandı.",
                    findings="Sorguyu doğrulayacak yeterli kanıt bulunamadı.",
                    sources=[],
                    success=False,
                )
            )
            unresolved.append("İlgili konu hakkında arşivde yeterli teknik kanıt bulunamadı.")
            return "Arşivde bu konuya ilişkin doğrulanabilir ayrıntılı bölüm bulunamadı."

        top_hit = hits[0]
        steps.append(
            ResearchStepResult(
                step_index=1,
                action="Konuyla en alakalı Seviye 2/3 bölümler tespit edildi.",
                findings=f"En yüksek skorlu kaynak: {top_hit.file_name} ({top_hit.title})",
                sources=[top_hit.file_path],
                success=True,
            )
        )

        expanded_content = self._expand_section_context(top_hit, query=plan.query)
        if len(steps) < plan.max_steps:
            steps.append(
                ResearchStepResult(
                    step_index=len(steps) + 1,
                    action="Bölüm içi komşu metin parçaları ile bağlam genişletildi.",
                    findings=f"Toplam {len(expanded_content)} karakterlik kaynak bağlamı derlendi.",
                    sources=[top_hit.file_path],
                    success=True,
                )
            )

        evidence_blocks: list[dict[str, Any]] = []
        seen_keys: set[tuple[int, Optional[int], Optional[str]]] = set()
        block_cap = 8 if multi_ent else 4
        for idx, h in enumerate(hits[:block_cap]):
            sources.append({
                "doc_id": h.doc_id,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "section_id": h.section_id,
                "page_number": h.page_number,
                "level": h.level,
            })
            key = (h.doc_id, h.chunk_id, h.section_id)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            evidence_blocks.append({
                "doc_id": h.doc_id,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number or 1,
                "section_id": h.section_id or "",
                "title": h.title,
                "content": expanded_content if idx == 0 else self._expand_section_context(h, query=plan.query),
            })

        ai_text, provider_used, sec_notes = self._run_provider_synthesis(
            plan=plan,
            evidence_blocks=evidence_blocks,
            steps=steps,
            unresolved=unresolved,
            task_instruction="Konuyu genişletilmiş bölüm kanıtlarına dayanarak net maddelerle ve sayfa/belge atfıyla açıkla.",
        )

        if ai_text:
            return (
                f"### 🔍 {top_hit.title}\n\n"
                f"**Ana Kaynak:** `{top_hit.file_name}` (Sayfa: {top_hit.page_number or 'Belirtilmemiş'})\n\n"
                f"{ai_text}"
                f"{self._security_badge(plan, provider_used, sec_notes)}"
            )

        return (
            f"### 🔍 {top_hit.title}\n\n"
            f"**Kaynak:** `{top_hit.file_name}` (Sayfa: {top_hit.page_number or 'Belirtilmemiş'})\n\n"
            f"{expanded_content}\n\n"
            f"> [!NOTE] Bu analiz orijinal belgedeki bölüm hiyerarşisi korunarak sunulmuştur."
        )

    def _execute_structured_analytics(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
        calculations: Optional[list[dict[str, Any]]] = None,
    ) -> str:
        """Faz 6: Excel/Bordro tablolarını yeniden kurar ve %100 deterministik Python hesaplaması yapar."""
        import re

        norm_q = normalize_turkish(plan.query.lower())
        q_tokens = [
            t for t in re.findall(r"[a-z0-9]+", norm_q)
            if len(t) >= 3 and t not in _QUERY_STOPWORDS
        ]

        # 1. Hücresi bulunan aktif Excel/tablo belgelerini tespit et
        docs_with_cells = {
            int(r[0])
            for r in self.catalog._conn.execute("SELECT DISTINCT doc_id FROM cells").fetchall()
        }
        named_docs = [d for d in self._resolve_named_documents(plan.query) if int(d["id"]) in docs_with_cells]
        hits = self.retrieval.search_multi_level(
            query=plan.query,
            top_k=6,
            include_level3=True,
        )
        candidate_docs: list[dict[str, Any]] = []
        seen_doc_ids: set[int] = set()
        for d in named_docs:
            did = int(d["id"])
            if did not in seen_doc_ids:
                candidate_docs.append(d)
                seen_doc_ids.add(did)
        for h in hits:
            if h.doc_id in docs_with_cells and h.doc_id not in seen_doc_ids:
                doc_row = self.catalog.get_document_by_id(h.doc_id)
                if doc_row:
                    candidate_docs.append(doc_row)
                    seen_doc_ids.add(h.doc_id)
        for did in sorted(docs_with_cells):
            if did not in seen_doc_ids:
                doc_row = self.catalog.get_document_by_id(did)
                if doc_row and doc_row.get("is_indexed") == 1 and not doc_row.get("is_deleted"):
                    candidate_docs.append(doc_row)
                    seen_doc_ids.add(did)

        if not candidate_docs:
            steps.append(
                ResearchStepResult(
                    step_index=1,
                    action="Yapısal Excel/tablo hücreleri katalogda arandı.",
                    findings="Hesaplama yapılabilecek yapısal tablo/hücre bulunamadı.",
                    sources=[],
                    success=False,
                )
            )
            unresolved.append("Sorguya uygun yapısal Excel/tablo verisi katalogda bulunamadı.")
            return "Arşivde bu sayısal sorgu için doğrulanabilir Excel/tablo hücresi bulunamadı."

        # 2. En uygun belge ve çalışma sayfasını (sheet) seç
        best_doc: Optional[dict[str, Any]] = None
        best_table = None
        best_score = -1.0
        tied_selection = False
        for doc in (named_docs or candidate_docs):
            did = int(doc["id"])
            tables = self.analytics.reconstruct_table(doc_id=did)
            doc_bonus = 4.0 if any(int(nd["id"]) == did for nd in named_docs) else 0.0
            for tbl in tables:
                if not tbl.rows:
                    continue
                norm_sheet = normalize_turkish(tbl.sheet_name.lower())
                score = doc_bonus
                if norm_sheet and norm_sheet in norm_q:
                    score += 12.0
                else:
                    sheet_words = [w for w in re.findall(r"[a-z0-9]+", norm_sheet) if len(w) >= 3]
                    score += sum(3.0 for w in sheet_words if w in norm_q)
                for hdr in tbl.headers:
                    norm_hdr = normalize_turkish(str(hdr)).strip()
                    if len(norm_hdr) < 2:
                        continue
                    if re.search(rf"(?<![a-z0-9]){re.escape(norm_hdr)}(?![a-z0-9])", norm_q):
                        score += 4.0
                    else:
                        hdr_words = [w for w in re.findall(r"[a-z0-9]+", norm_hdr) if len(w) >= 3]
                        score += sum(
                            1.5 for w in hdr_words
                            if any(qt == w or (len(w) >= 4 and qt.startswith(w)) for qt in q_tokens)
                        )
                if score > best_score:
                    best_score = score
                    best_doc = doc
                    best_table = tbl
                    tied_selection = False
                elif score == best_score:
                    tied_selection = True

        if tied_selection:
            unresolved.append("Birden fazla belge/sayfa aynı derecede eşleşti; seçim gerekli.")
            return "Hesaplama yapılmadı: belge ve çalışma sayfasını açıkça belirtin."
        if best_doc is None or best_table is None:
            unresolved.append("Excel belgeleri bulundu ancak hesaplanabilir veri satırı içeren sayfa oluşturulamadı.")
            return "Excel belgelerinde hesaplama yapılabilecek yapısal veri satırı tespit edilemedi."

        sources.append({
            "doc_id": int(best_doc["id"]),
            "file_name": best_doc["file_name"],
            "file_path": best_doc["file_path"],
            "page_number": 1,
        })
        steps.append(
            ResearchStepResult(
                step_index=1,
                action="Sayısal verileri içeren tablolar ve hücreler arandı.",
                findings=f"`{best_doc['file_name']}` ({best_table.sheet_name}) tablosu ve {len(best_table.rows)} veri satırı seçildi.",
                sources=[best_doc["file_path"]],
                success=True,
            )
        )

        # 3. İşlem türünü ve hedef sütun(lar)ı belirle
        if "ortalama" in norm_q:
            op = "AVG"
        elif "en yuksek" in norm_q or "maksimum" in norm_q:
            op = "MAX"
        elif "en dusuk" in norm_q or "minimum" in norm_q:
            op = "MIN"
        elif "kac adet" in norm_q or "sayisi" in norm_q:
            op = "COUNT"
        else:
            op = "SUM"

        exact_or_stem_hits: list[str] = []
        partial_token_hits: list[str] = []
        for hdr in best_table.headers:
            norm_hdr = normalize_turkish(str(hdr)).strip()
            if len(norm_hdr) < 2:
                continue
            hdr_tokens = [w for w in re.findall(r"[a-z0-9]+", norm_hdr) if len(w) >= 3]
            if re.search(rf"(?<![a-z0-9]){re.escape(norm_hdr)}(?![a-z0-9])", norm_q):
                exact_or_stem_hits.append(hdr)
            elif hdr_tokens and all(
                any(qt == ht or (len(ht) >= 4 and qt.startswith(ht)) for qt in q_tokens)
                for ht in hdr_tokens
            ):
                exact_or_stem_hits.append(hdr)
            else:
                long_tokens = [w for w in hdr_tokens if len(w) >= 4]
                if long_tokens and any(
                    any(qt == wt or qt.startswith(wt) for qt in q_tokens)
                    for wt in long_tokens
                ):
                    partial_token_hits.append(hdr)

        matched_columns = exact_or_stem_hits or partial_token_hits

        if not matched_columns or best_score <= 0.0:
            unresolved.append(
                f"Sorgudaki hedef sütun/sayfa tam eşleşmedi. Seçilen sayfa: `{best_table.sheet_name}`, "
                f"mevcut sütunlar: {', '.join(best_table.headers)}."
            )
            steps.append(
                ResearchStepResult(
                    step_index=2,
                    action="Hedef sütun ve çalışma sayfası eşleştirmesi denetlendi.",
                    findings="Belirsiz sütun/sayfa seçimi nedeniyle tahmin yapılmadı.",
                    sources=[],
                    success=False,
                )
            )
            return (
                "### 📊 Yapısal Veri ve Analitik Hazırlık Raporu\n"
                f"- **Gizlilik Durumu:** `{plan.confidentiality.value.upper()}` (Yerel hesaplama zorunlu)\n"
                f"- **Tespit Edilen Belge ve Sayfa:** `{best_doc['file_name']}` → `{best_table.sheet_name}`\n"
                f"- **Mevcut Sütunlar:** {', '.join(f'`{h}`' for h in best_table.headers)}\n"
                "- **Analitik Durumu:** Sütun tam eşleşmediği için varsayımsal hesaplama yapılmadı; Veri Analizi ekranından ilgili sayfa ve sütunu seçin."
            )

        # Resolve conditions before arithmetic; never silently discard a filter.
        try:
            row_filter, filter_labels = self.analytics.query_filter(best_table, plan.query)
        except ValueError as exc:
            unresolved.append(str(exc))
            return f"Hesaplama yapılmadı: {exc}"

        # 4. Python deterministik hesaplama ve hücre kanıtı
        calc_blocks: list[str] = []
        if filter_labels:
            calc_blocks.append("Uygulanan filtreler: " + "; ".join(filter_labels))
        calc_errors: list[str] = []
        for col in matched_columns:
            try:
                res = self.analytics.calculate_metric(table=best_table, target_column=col, operation=op, filter_fn=row_filter)
            except ValueError as exc:
                calc_errors.append(f"`{col}`: {exc}")
                continue
            if res.row_count == 0:
                calc_errors.append(f"`{col}` sütununda sayısal değer bulunamadı.")
                continue
            coords = [c["cell_address"] for c in res.contributing_cells]
            if len(coords) > 4:
                coord_span = f"{coords[0]}..{coords[-1]} ({len(coords)} hücre)"
            else:
                coord_span = ", ".join(coords)
            if calculations is not None:
                calculations.append({
                    "operation": op,
                    "column": col,
                    "sheet": best_table.sheet_name,
                    "expression": f"{op}({best_table.sheet_name}!{col})",
                    "operands": [str(c.get("raw_value")) for c in res.contributing_cells[:25] if c.get("raw_value") is not None],
                    "result": str(res.result_value),
                    "unit": res.currency_or_unit,
                    "row_count": res.row_count,
                    "cell_refs": [f"{best_table.sheet_name}!{ca}" for ca in coords],
                    "verified": bool(res.is_exact_math),
                })
            if sources and not sources[-1].get("cell_address") and coords:
                sources[-1]["cell_address"] = f"{best_table.sheet_name}!{coord_span}"
            calc_blocks.append(
                f"- {res.summary}\n"
                f"  - **Hücre Kanıtı:** `{best_doc['file_name']}!{best_table.sheet_name}!{coord_span}`"
            )

        if not any(block.startswith("- ") for block in calc_blocks):
            unresolved.append("Hesaplama çalıştırılamadı: " + "; ".join(calc_errors))
            steps.append(
                ResearchStepResult(
                    step_index=2,
                    action="Python deterministik hesaplama motoru çalıştırıldı.",
                    findings="; ".join(calc_errors) or "Geçerli sayısal veri bulunamadı.",
                    sources=[],
                    success=False,
                )
            )
            return (
                "### 📊 Yapısal Veri Analizi\n"
                f"- **Belge / Sayfa:** `{best_doc['file_name']}` → `{best_table.sheet_name}`\n"
                "- **Sonuç:** Doğrulanabilir sayısal değer elde edilemedi (" + "; ".join(calc_errors) + ")."
            )

        steps.append(
            ResearchStepResult(
                step_index=2,
                action="Python deterministik hesaplama motoru çalıştırıldı.",
                findings=f"{len(calc_blocks)} sütun için kuruşu kuruşuna kesin sonuç hesaplandı ({op}).",
                sources=[best_doc["file_path"]],
                success=True,
            )
        )
        if calc_errors:
            unresolved.extend(calc_errors)

        return (
            "### 📊 Kesin Yapısal Veri Analizi (Faz 6 — Python Hesaplama Motoru)\n"
            f"- **Kaynak Belge:** `{best_doc['file_name']}`\n"
            f"- **Çalışma Sayfası:** `{best_table.sheet_name}`\n"
            f"- **Gizlilik / İşlem Modu:** `{plan.confidentiality.value.upper()}` (Deterministik yerel hesaplama · LLM aritmetiği yok)\n\n"
            + "\n".join(calc_blocks)
        )

    def _execute_entity_relation(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
    ) -> str:
        """Faz 7 destekli varlık ve ilişki araştırması: Bilgi grafı + hibrit aramayı tüm hedef varlıklar için birleştirir."""
        entities = [e.strip() for e in plan.target_entities if e and e.strip()][:4]
        if not entities:
            fallback_ent = plan.ai_search_queries[0] if plan.ai_analysis_used and plan.ai_search_queries else plan.query
            entities = [fallback_ent]
        target_entity = entities[0]
        entities_label = ", ".join(f"`{e}`" for e in entities)

        graph_matches: list[dict[str, Any]] = []
        seen_graph_docs: set[int] = set()
        for ent in entities:
            for m in self.relations.find_documents_by_entity(ent):
                did = int(m["doc_id"])
                if did not in seen_graph_docs:
                    seen_graph_docs.add(did)
                    graph_matches.append(m)

        discrepancy_notes: list[str] = []
        project_codes = list(plan.target_documents)
        for m in graph_matches:
            for k in m.get("matched_keys", []):
                if "-" in k and any(ch.isdigit() for ch in k) and k not in project_codes:
                    project_codes.append(k)
        for p_code in project_codes:
            eco = self.relations.get_project_ecosystem(p_code)
            for doc_entry in eco.documents:
                if not any(g["doc_id"] == doc_entry["doc_id"] for g in graph_matches):
                    graph_matches.append({
                        "doc_id": doc_entry["doc_id"],
                        "file_name": doc_entry["file_name"],
                        "file_path": doc_entry["file_path"],
                        "category": doc_entry["category"],
                        "matched_keys": [p_code],
                        "relation_types": ["belongs_to_project"],
                    })
            for disc in eco.discrepancies:
                discrepancy_notes.append(f"⚠️ **[{disc.severity}] {disc.issue_type}:** {disc.detail}")

        if len(entities) >= 2:
            per_ent_lists: list[list[MultiLevelSearchResult]] = []
            for ent in entities:
                ent_norm = normalize_turkish(ent.lower())
                ent_qs = [ent] + [
                    sq for sq in plan.ai_search_queries
                    if ent_norm in normalize_turkish(sq.lower()) and sq != ent
                ]
                ent_hits = self._search_multi_level_fused(
                    queries=ent_qs[:3],
                    top_k=4,
                    max_per_document=1,
                )
                if not self._has_grounded_evidence(ent, plan, ent_hits):
                    ent_hits = []
                per_ent_lists.append(ent_hits)
            hits: list[MultiLevelSearchResult] = []
            seen_doc_hits: set[int] = set()
            max_len = max((len(lst) for lst in per_ent_lists), default=0)
            target_hit_cap = max(6, min(8, len(entities) * 3))
            for r_i in range(max_len):
                for lst in per_ent_lists:
                    if r_i < len(lst) and lst[r_i].doc_id not in seen_doc_hits:
                        seen_doc_hits.add(lst[r_i].doc_id)
                        hits.append(lst[r_i])
                    if len(hits) >= target_hit_cap:
                        break
                if len(hits) >= target_hit_cap:
                    break
        else:
            entity_queries = [target_entity]
            for sq in plan.ai_search_queries:
                if sq not in entity_queries:
                    entity_queries.append(sq)
            hits = self._search_multi_level_fused(
                queries=entity_queries[:3],
                top_k=6,
                max_per_document=1,
            )
            if not self._has_grounded_evidence(target_entity, plan, hits):
                hits = []

        # Graf eşleşmesi olup hibrit aramada olmayan belgeler için Seviye 1/3 bağlamını tamamla
        hit_doc_ids = {h.doc_id for h in hits}
        combined_count = len(hit_doc_ids | {g["doc_id"] for g in graph_matches})

        steps.append(
            ResearchStepResult(
                step_index=1,
                action=f"{entities_label} varlıkları için bilgi grafı ve arşiv tarandı." if len(entities) >= 2 else f"'{target_entity}' varlığı için bilgi grafı ve arşiv tarandı.",
                findings=f"{combined_count} ilişkili belge tespit edildi ({len(graph_matches)} graf kaydı, {len(hits)} arama eşleşmesi).",
                sources=list(dict.fromkeys([g["file_path"] for g in graph_matches] + [h.file_path for h in hits])),
                success=combined_count > 0,
            )
        )

        if combined_count == 0:
            unresolved.append(f"'{', '.join(entities)}' varlığı ile ilişkili doğrulanabilir arşiv belgesi bulunamadı.")
            return f"Arşivde {entities_label} ile ilişkili doğrulanabilir belge bulunamadı."

        evidence_blocks: list[dict[str, Any]] = []
        seen_source_ids: set[int] = set()
        expand_ref = plan.query if len(entities) >= 2 else target_entity
        for h in hits:
            seen_source_ids.add(h.doc_id)
            sources.append({
                "doc_id": h.doc_id,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number,
                "level": h.level,
            })
            evidence_blocks.append({
                "doc_id": h.doc_id,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number or 1,
                "section_id": h.section_id or "",
                "title": h.title,
                "content": self._expand_section_context(h, query=expand_ref),
            })

        for g in graph_matches:
            did = int(g["doc_id"])
            if did in seen_source_ids:
                continue
            seen_source_ids.add(did)
            sources.append({
                "doc_id": did,
                "file_name": g["file_name"],
                "file_path": g["file_path"],
                "page_number": 1,
                "level": 1,
            })
            profs = self.catalog.get_all_document_profiles()
            prof = next((p for p in profs if p.doc_id == did), None)
            evidence_blocks.append({
                "doc_id": did,
                "file_name": g["file_name"],
                "file_path": g["file_path"],
                "page_number": 1,
                "section_id": "",
                "title": prof.subject if prof else g["file_name"],
                "content": prof.overall_summary if prof else self._get_document_overview_content(did, max_chunks=2),
            })

        task_prompt = (
            f"{', '.join(entities)} varlıklarının her biri için belgelerdeki bilgileri ayrı ayrı çıkarıp soruyu eksiksiz yanıtla."
            if len(entities) >= 2
            else f"'{target_entity}' varlığının geçtiği belgelerdeki rolünü, görevini veya ilişkisini özetle."
        )
        ai_text, provider_used, sec_notes = self._run_provider_synthesis(
            plan=plan,
            evidence_blocks=evidence_blocks,
            steps=steps,
            unresolved=unresolved,
            task_instruction=task_prompt,
            max_blocks=max(6, min(10, len(evidence_blocks))),
        )

        lines = [
            f"### 👥 Varlık İlişki Haritası: {entities_label}\n",
            f"Arşivde {entities_label} ile ilişkili bulunan belgeler:\n",
        ]
        idx_num = 1
        for h in hits:
            lines.append(f"{idx_num}. **`{h.file_name}`** (Seviye {h.level}): {h.title}")
            idx_num += 1
        for g in graph_matches:
            if any(h.doc_id == g["doc_id"] for h in hits):
                continue
            keys_str = ", ".join(g.get("matched_keys", [])) or "-"
            lines.append(f"{idx_num}. **`{g['file_name']}`** (Bilgi Grafı): Eşleşen anahtarlar: `{keys_str}`")
            idx_num += 1

        if discrepancy_notes:
            lines.append("\n#### ⚠️ Çapraz Belge Tutarsızlık Uyarıları")
            lines.extend(discrepancy_notes)

        if ai_text:
            lines.append(f"\n#### İlişki Özeti ({provider_used})\n{ai_text}")

        return "\n".join(lines) + self._security_badge(plan, provider_used, sec_notes)

    def _execute_hybrid_general(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
    ) -> str:
        """Genel araştırma ve sentez."""
        queries = self._effective_search_queries(plan)
        multi_ent = len(plan.target_entities) >= 2
        hits = self._search_multi_level_fused(
            queries=queries,
            top_k=max(6, min(8, len(plan.target_entities) * 3)) if multi_ent else 6,
            max_per_document=2 if multi_ent else 3,
            balance_across_queries=multi_ent,
        )
        grounded = self._has_grounded_evidence(plan.query, plan, hits)

        if not hits or not grounded:
            steps.append(
                ResearchStepResult(
                    step_index=1,
                    action="Üç seviyeli hibrit arama icra edildi.",
                    findings="Sorguyu doğrulayacak yeterli arşiv kanıtı bulunamadı.",
                    sources=[],
                    success=False,
                )
            )
            unresolved.append("Soruyla ilgili arşivde doğrulanabilir bilgi bulunamadı.")
            return "Belirtilen soruyla ilgili arşivde doğrulanabilir bir kaynak bulunamadı."

        steps.append(
            ResearchStepResult(
                step_index=1,
                action="Üç seviyeli hibrit arama icra edildi.",
                findings=f"{len(hits)} adet kanıt toplandı.",
                sources=[h.file_path for h in hits],
                success=True,
            )
        )

        expand_q = queries[0] if queries else plan.query
        expanded_first = self._expand_section_context(hits[0], query=expand_q)
        evidence_blocks: list[dict[str, Any]] = []
        block_cap = 8 if multi_ent else 5
        for idx, h in enumerate(hits[:block_cap]):
            sources.append({
                "doc_id": h.doc_id,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number,
                "section_id": h.section_id,
                "level": h.level,
            })
            evidence_blocks.append({
                "doc_id": h.doc_id,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number or 1,
                "section_id": h.section_id or "",
                "title": h.title,
                "content": expanded_first if idx == 0 else self._expand_section_context(h, query=plan.query),
            })

        ai_text, provider_used, sec_notes = self._run_provider_synthesis(
            plan=plan,
            evidence_blocks=evidence_blocks,
            steps=steps,
            unresolved=unresolved,
            task_instruction="Sorguyu verilen kanıtlardaki kesin bilgilerle, belge ve sayfa kaynaklarını belirterek yanıtla.",
            max_blocks=max(6, min(8, len(evidence_blocks))),
        )

        if ai_text:
            return f"**Araştırma Sonucu ({provider_used}):**\n\n{ai_text}{self._security_badge(plan, provider_used, sec_notes)}"

        return f"**Araştırma Sonucu:**\n\n{expanded_first}"
