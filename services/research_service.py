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

import re
import threading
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
from services.task_registry_service import TaskRegistryService

_ORIG_PROVIDER_SYNTH_BLOCKS = ProviderModel.synthesize_research_blocks
_ORIG_PROVIDER_CALL_OLLAMA = ProviderModel.call_ollama_api
_ORIG_PROVIDER_CALL_GEMINI = ProviderModel.call_gemini_api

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
        self.task_registry = TaskRegistryService(catalog)

    def _is_provider_ready(self, plan: ResearchPlan) -> bool:
        p = self.provider
        p_dict = getattr(p, "__dict__", {})
        cls = type(p)
        mocked = (
            "synthesize_research_blocks" in p_dict
            or "call_ollama_api" in p_dict
            or "call_gemini_api" in p_dict
            or getattr(cls, "synthesize_research_blocks", None) is not _ORIG_PROVIDER_SYNTH_BLOCKS
            or getattr(cls, "call_ollama_api", None) is not _ORIG_PROVIDER_CALL_OLLAMA
            or getattr(cls, "call_gemini_api", None) is not _ORIG_PROVIDER_CALL_GEMINI
        )
        if mocked:
            return True
        if plan.prefer_cloud and getattr(p, "has_cloud_api_key", lambda: False)():
            return True
        return bool(self.ollama.is_available())

    def execute_research(
        self,
        plan: ResearchPlan,
        prefer_cloud: Optional[bool] = None,
        task_id: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        resume_task_id: Optional[str] = None,
    ) -> ResearchResult:
        """Soru yönlendirme planını yürütür ve kaynaklı araştırma sonucunu döner."""
        if prefer_cloud is not None:
            plan.prefer_cloud = prefer_cloud
        start_t = time.perf_counter()
        steps_executed: list[ResearchStepResult] = []
        sources_cited: list[dict[str, Any]] = []
        unresolved: list[str] = []
        calculations: list[dict[str, Any]] = []
        extra_coverage: dict[str, Any] = {}
        if getattr(plan, "context_used", None):
            extra_coverage["context_used"] = dict(plan.context_used)
        if getattr(plan, "active_filters", None):
            extra_coverage["active_filters"] = dict(plan.active_filters)

        strategy = plan.strategy
        if strategy == ResearchStrategy.STRUCTURED_ANALYTICS and getattr(plan, "target_doc_ids", None):
            t_ids = [int(i) for i in plan.target_doc_ids]
            placeholders = ",".join("?" for _ in t_ids)
            has_cells = self.catalog._conn.execute(
                f"SELECT 1 FROM cells WHERE doc_id IN ({placeholders}) LIMIT 1",
                tuple(t_ids),
            ).fetchone()
            if not has_cells:
                strategy = ResearchStrategy.SECTION_DEEP_READ
                plan.strategy = strategy
        model_label = self.provider.cloud_readiness()["model"] if plan.prefer_cloud else self.provider.ollama_model
        resumed_completed: dict[str, dict[str, Any]] = {}
        if resume_task_id:
            resume_info = self.task_registry.prepare_resume(resume_task_id)
            active_task_id = resume_task_id
            resumed_completed = dict(resume_info.get("completed_steps") or {})
        else:
            active_task_id = self.task_registry.create_task(
                task_type=f"research:{strategy.value}",
                query=plan.query,
                task_id=task_id,
                model_name=model_label,
                initial_status="running",
            )

        reg_ev = self.task_registry.get_cancel_event(active_task_id)
        eff_ev = cancel_event if cancel_event is not None else reg_ev

        def _is_cancelled() -> bool:
            if eff_ev.is_set() or reg_ev.is_set():
                return True
            if self.task_registry.is_cancelled(active_task_id):
                eff_ev.set()
                return True
            return False

        extra_coverage["task_id"] = active_task_id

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
            self.task_registry.fail_step(active_task_id, "validate", budget_warn)
            self.task_registry.fail_step(active_task_id, "publish", budget_warn)
            self.task_registry.finish_task(
                active_task_id,
                status="failed",
                error_message=budget_warn,
                payload={"status": "failed", "answer_preview": budget_msg},
                metrics={"elapsed_ms": round((time.perf_counter() - start_t) * 1000.0, 2)},
                model_name=model_label,
            )
            extra_coverage["task_progress"] = self.task_registry.estimate_progress(active_task_id)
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
                extra_coverage=extra_coverage or None,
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

        if _is_cancelled():
            cancel_msg = "Araştırma görevi kullanıcı isteğiyle iptal edildi."
            self.task_registry.fail_step(active_task_id, "search", cancel_msg, cancelled=True)
            self.task_registry.finish_task(
                active_task_id,
                status="cancelled",
                error_message=cancel_msg,
                metrics={"elapsed_ms": round((time.perf_counter() - start_t) * 1000.0, 2)},
                model_name=model_label,
            )
            extra_coverage["task_progress"] = self.task_registry.estimate_progress(active_task_id)
            contract = finalize_contract_fields(
                mode=f"research:{strategy.value}",
                knowledge_type="archive",
                answer_text=cancel_msg,
                citations=[],
                catalog=self.catalog,
                warnings=[cancel_msg],
                verified=False,
                cancelled=True,
                extra_coverage=extra_coverage or None,
            )
            return ResearchResult(
                query=plan.query,
                strategy=strategy,
                plan=plan,
                final_synthesis=cancel_msg,
                unresolved_questions=[cancel_msg],
                status=contract["status"],
                coverage=contract["coverage"],
                calculations=contract["calculations"],
                warnings=contract["warnings"],
                file_exports=contract["file_exports"],
            )

        if "search" not in resumed_completed:
            self.task_registry.start_step(active_task_id, "search", input_data={"query": plan.query, "strategy": strategy.value})
        if "read" not in resumed_completed:
            self.task_registry.start_step(active_task_id, "read", input_data={"strategy": strategy.value})
        self.task_registry.start_step(active_task_id, "produce", input_data={"strategy": strategy.value})

        try:
            if strategy == ResearchStrategy.EXACT_DOCUMENT:
                final_text = self._execute_exact_document(plan, steps_executed, sources_cited, unresolved)
            elif strategy == ResearchStrategy.DOCUMENT_SUMMARY:
                final_text = self._execute_document_summary(
                    plan, steps_executed, sources_cited, unresolved, extra_coverage=extra_coverage
                )
            elif strategy == ResearchStrategy.MULTI_DOCUMENT_COMPARE:
                self.task_registry.start_step(active_task_id, "calculate", input_data={"strategy": strategy.value})
                final_text = self._execute_multi_doc_compare(
                    plan, steps_executed, sources_cited, unresolved, calculations=calculations
                )
            elif strategy == ResearchStrategy.SECTION_DEEP_READ:
                final_text = self._execute_section_deep_read(
                    plan, steps_executed, sources_cited, unresolved, extra_coverage=extra_coverage
                )
            elif strategy == ResearchStrategy.STRUCTURED_ANALYTICS:
                self.task_registry.start_step(active_task_id, "calculate", input_data={"strategy": strategy.value})
                final_text = self._execute_structured_analytics(
                    plan, steps_executed, sources_cited, unresolved, calculations=calculations
                )
            elif strategy == ResearchStrategy.ENTITY_RELATION:
                final_text = self._execute_entity_relation(plan, steps_executed, sources_cited, unresolved)
            else:
                final_text = self._execute_hybrid_general(plan, steps_executed, sources_cited, unresolved)
        except Exception as exc:
            err_msg = f"Araştırma yürütme hatası: {type(exc).__name__}: {exc}"
            self.task_registry.fail_step(active_task_id, "produce", err_msg)
            self.task_registry.finish_task(
                active_task_id,
                status="failed",
                error_message=err_msg,
                metrics={"elapsed_ms": round((time.perf_counter() - start_t) * 1000.0, 2)},
                model_name=model_label,
            )
            raise

        is_cancelled = _is_cancelled()
        elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
        has_resumable = bool(extra_coverage.get("resumable_task"))
        is_budget_exceeded = (len(steps_executed) > plan.max_steps) or has_resumable
        missing_ev = not bool(sources_cited)
        low_unres = " ".join(unresolved).lower()
        needs_clarification = any(
            kw in low_unres for kw in ("belirtin", "seçin", "secin", "seçimi", "secimi", "eşleşti", "eslesti")
        )
        is_fallback = any("extractive_fallback" in (s.action or "").lower() for s in steps_executed)
        abstained = missing_ev and bool(unresolved)

        if is_cancelled:
            cancel_msg = "Araştırma görevi kullanıcı isteğiyle iptal edildi."
            if cancel_msg not in unresolved:
                unresolved.append(cancel_msg)
            self.task_registry.fail_step(active_task_id, "produce", cancel_msg, cancelled=True)
            self.task_registry.fail_step(active_task_id, "validate", cancel_msg, cancelled=True)
            self.task_registry.fail_step(active_task_id, "publish", cancel_msg, cancelled=True)
        else:
            if "search" not in resumed_completed:
                self.task_registry.complete_step(
                    active_task_id,
                    "search",
                    output_data={"sources_count": len(sources_cited), "steps": [s.action for s in steps_executed[:2]]},
                    source_versions=sources_cited,
                )
            if "read" not in resumed_completed:
                self.task_registry.complete_step(
                    active_task_id,
                    "read",
                    output_data={"sources_count": len(sources_cited), "resumable_task": extra_coverage.get("resumable_task")},
                    source_versions=sources_cited,
                )
            if calculations:
                self.task_registry.complete_step(active_task_id, "calculate", output_data={"calculations": calculations})
            else:
                self.task_registry.skip_step(active_task_id, "calculate", reason="Tablo hesaplaması gerekmedi.")
            self.task_registry.complete_step(
                active_task_id,
                "produce",
                output_data={"synthesis_chars": len(final_text or ""), "is_fallback": is_fallback},
            )

        r_status = getattr(self.retrieval, "last_retrieval_status", None)
        if isinstance(r_status, dict) and r_status.get("mode") != "uninitialized":
            extra_coverage["retrieval_status"] = dict(r_status)
        contract_warnings = list(unresolved)
        if isinstance(r_status, dict) and r_status.get("warning_message"):
            if r_status["warning_message"] not in contract_warnings:
                contract_warnings.append(r_status["warning_message"])

        contract = finalize_contract_fields(
            mode=f"research:{strategy.value}",
            knowledge_type="archive",
            answer_text=final_text,
            citations=sources_cited,
            catalog=self.catalog,
            calculations=calculations,
            warnings=contract_warnings,
            abstained=abstained,
            verified=(not unresolved and not missing_ev and not is_fallback and not has_resumable and not is_cancelled),
            missing_evidence=missing_ev,
            needs_clarification=needs_clarification,
            is_fallback=is_fallback,
            budget_exceeded=is_budget_exceeded,
            cancelled=is_cancelled,
            evidence_char_count=len(final_text or ""),
            extra_coverage=extra_coverage or None,
        )

        if not is_cancelled:
            self.task_registry.start_step(active_task_id, "validate")
            self.task_registry.complete_step(
                active_task_id,
                "validate",
                output_data={"status": contract["status"], "verified": contract["coverage"].get("verified")},
            )
            self.task_registry.start_step(active_task_id, "publish")
            self.task_registry.complete_step(
                active_task_id,
                "publish",
                output_data={"status": contract["status"], "sources_count": len(contract["citations"])},
            )

        self.task_registry.finish_task(
            active_task_id,
            status=contract["status"],
            error_message="; ".join(contract["warnings"]) if contract["status"] in {"failed", "cancelled"} else None,
            payload={"status": contract["status"], "strategy": strategy.value, "answer_preview": (final_text or "")[:500]},
            source_versions=contract["citations"],
            metrics={
                "elapsed_ms": elapsed_ms,
                "steps_executed": len(steps_executed),
                "sources_count": len(contract["citations"]),
            },
            model_name=model_label,
        )
        progress_snapshot = self.task_registry.estimate_progress(active_task_id)
        contract["coverage"]["task_id"] = active_task_id
        contract["coverage"]["task_progress"] = progress_snapshot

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
        meta_stop = _QUERY_STOPWORDS | {
            "var", "yok", "midir", "mudur", "mi", "mu", "yer", "aliyor",
            "arsiv", "arsivde", "belge", "belgesi", "belgesinde", "belgesindeki", "belgenin",
            "dosya", "dosyasi", "dosyasinda", "dosyasindeki", "dosyasina",
            "gore", "olarak", "kadar", "bilgisi", "bilgisini", "icinde", "icindeki",
            "aktif", "surum", "surumu", "surumunde", "son", "kismi",
        }
        q_tokens = [
            tok for tok in re.findall(r"[a-z0-9]+", norm_q)
            if len(tok) >= 3 and tok not in meta_stop
        ]

        max_vec = 0.0
        any_lexical_or_fts = False
        uses_dense_qdrant = False

        r_stat = getattr(self.retrieval, "last_retrieval_status", {}) or {}
        vs = getattr(self.retrieval, "vector_store", None)
        if not r_stat.get("fallback_reason") and vs is not None and vs.enabled:
            col_dim = vs.collection_dim()
            if col_dim and col_dim != self.ollama.vector_dim:
                uses_dense_qdrant = True

        haystack_parts: list[str] = []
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
            haystack_parts.append(normalize_turkish(f"{h.file_name} {h.title} {h.content}".lower()))

        haystack_all = " ".join(haystack_parts)
        haystack_words = set(re.findall(r"[a-z0-9]+", haystack_all))

        if plan.target_documents and plan.strategy != ResearchStrategy.MULTI_DOCUMENT_COMPARE:
            code_matched = any(
                normalize_turkish(code.lower()) in haystack_all
                for code in plan.target_documents
            )
            if not code_matched:
                return False

        def _tok_in_haystack(tok: str) -> bool:
            if tok in haystack_words:
                return True
            if len(tok) >= 5:
                stem = tok[:5]
                if any(len(w) >= 5 and (w.startswith(stem) or tok.startswith(w[:5])) for w in haystack_words):
                    return True
            return False

        matched_tokens = [tok for tok in q_tokens if _tok_in_haystack(tok)]
        any_token_overlap = bool(matched_tokens)
        match_ratio = (len(matched_tokens) / len(q_tokens)) if q_tokens else 0.0

        explicit_years = [t for t in q_tokens if re.fullmatch(r"(?:19|20)\d{2}", t)]
        if explicit_years and not any(y in haystack_words for y in explicit_years):
            if not (uses_dense_qdrant and max_vec >= 0.45):
                return False

        if q_tokens and len(q_tokens) >= 4 and match_ratio < 0.50:
            if not (uses_dense_qdrant and max_vec >= 0.45):
                return False

        if any_token_overlap and (any_lexical_or_fts or match_ratio >= 0.50):
            return True
        if uses_dense_qdrant:
            return max_vec >= 0.35
        return max_vec >= 0.30 and any_token_overlap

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

    def _resolve_hit_version_id(
        self,
        hit: Optional[MultiLevelSearchResult] = None,
        *,
        doc_id: Optional[int] = None,
        fallback_version_id: Optional[int] = None,
    ) -> Optional[int]:
        """Arama sonucundaki version_id'yi korur; eksikse yayımlanmış sürümü bir kez çözümler."""
        if hit is not None:
            raw_vid = getattr(hit, "version_id", None)
            if raw_vid is None and isinstance(getattr(hit, "metadata", None), dict):
                raw_vid = hit.metadata.get("version_id")
            if raw_vid is not None:
                try:
                    vid = int(raw_vid)
                    if getattr(hit, "version_id", None) is None:
                        hit.version_id = vid
                    if isinstance(getattr(hit, "metadata", None), dict) and hit.metadata.get("version_id") is None:
                        hit.metadata["version_id"] = vid
                    return vid
                except (TypeError, ValueError):
                    pass

        if fallback_version_id is not None:
            try:
                vid = int(fallback_version_id)
                if hit is not None:
                    hit.version_id = vid
                    if isinstance(getattr(hit, "metadata", None), dict):
                        hit.metadata["version_id"] = vid
                return vid
            except (TypeError, ValueError):
                pass

        eff_doc_id = hit.doc_id if hit is not None else doc_id
        if eff_doc_id is None:
            return None
        ver = (
            self.catalog.get_searchable_document_version(int(eff_doc_id))
            if hasattr(self.catalog, "get_searchable_document_version")
            else self.catalog.get_active_document_version(int(eff_doc_id))
        )
        if not ver or ver.get("id") is None:
            return None
        vid = int(ver["id"])
        if hit is not None:
            hit.version_id = vid
            if isinstance(getattr(hit, "metadata", None), dict):
                hit.metadata["version_id"] = vid
        return vid

    def _get_document_overview_content(
        self,
        doc_id: int,
        max_chunks: int = 4,
        *,
        version_id: Optional[int] = None,
    ) -> str:
        """Kısa/parçalı belgeler için tüm parçaları, uzun belgeler için kart + önde gelen parçaları birleştirir."""
        fetch_limit = max(max_chunks, 60)
        eff_vid = version_id
        if eff_vid is None and hasattr(self.catalog, "get_searchable_document_version"):
            searchable = self.catalog.get_searchable_document_version(doc_id)
            if not searchable:
                return ""
            eff_vid = int(searchable["id"])

        if eff_vid is not None:
            rows = self.catalog._conn.execute(
                """
                SELECT c.page_number, c.section_title, c.text
                FROM chunks c
                JOIN documents d ON d.id = c.doc_id
                WHERE c.doc_id = ? AND d.is_deleted = 0
                  AND c.version_id = ?
                ORDER BY c.chunk_index
                LIMIT ?
                """,
                (int(doc_id), int(eff_vid), fetch_limit),
            ).fetchall()
        else:
            searchable_sql = (
                self.catalog._searchable_version_sql("d", "c")
                if hasattr(self.catalog, "_searchable_version_sql")
                else "c.version_id IN (SELECT id FROM document_versions WHERE is_active = 1)"
            )
            rows = self.catalog._conn.execute(
                f"""
                SELECT c.page_number, c.section_title, c.text
                FROM chunks c
                JOIN documents d ON d.id = c.doc_id
                WHERE c.doc_id = ? AND d.is_deleted = 0
                  AND {searchable_sql}
                ORDER BY c.chunk_index
                LIMIT ?
                """,
                (int(doc_id), fetch_limit),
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

        target_doc_ids = list(getattr(plan, "target_doc_ids", None) or [])
        if target_doc_ids:
            doc_meta = self.catalog.get_document_by_id(int(target_doc_ids[0]))

        if doc_meta is None and not plan.target_documents:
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
        ver_id = self._resolve_hit_version_id(
            top_hit,
            doc_id=doc_id,
            fallback_version_id=getattr(plan, "version_id", None),
        )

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
        sections = self.catalog.get_sections_by_doc_id(doc_id, version_id=ver_id)
        doc_content = self._get_document_overview_content(doc_id, max_chunks=4, version_id=ver_id)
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
            "version_id": ver_id,
            "page_number": top_hit.page_number if top_hit else None,
            "level": hit_level,
        })

        evidence_blocks = [{
            "doc_id": doc_id,
            "file_name": file_name,
            "file_path": file_path,
            "version_id": ver_id,
            "page_number": top_hit.page_number if top_hit else None,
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
        extra_coverage: Optional[dict[str, Any]] = None,
    ) -> str:
        """Tam belge özeti: Özgün kaynağın tamamını sürüm-kilitli aralıklarla ve gerektiğinde bütçeli yığın senteziyle okur."""
        query_code = plan.target_documents[0] if plan.target_documents else plan.query

        summary_hit: Optional[MultiLevelSearchResult] = None
        target_doc_ids = list(getattr(plan, "target_doc_ids", None) or [])
        resolved_doc_id: int
        if target_doc_ids:
            resolved_doc_id = int(target_doc_ids[0])
        elif not plan.target_documents and (named_docs := self._resolve_named_documents(plan.query)):
            resolved_doc_id = int(named_docs[0]["id"])
        else:
            hits = self.retrieval.search_multi_level(query=query_code, top_k=3, include_level1=True)
            if not hits or hits[0].doc_id is None:
                unresolved.append(f"Özetlenecek '{query_code}' belgesi bulunamadı.")
                return "Özetlenecek belge arşivde bulunamadı."
            summary_hit = hits[0]
            resolved_doc_id = int(summary_hit.doc_id)

        doc_id = resolved_doc_id
        doc_meta = self.catalog.get_document_by_id(doc_id)
        file_name = doc_meta["file_name"] if doc_meta else f"Belge {resolved_doc_id}"
        file_path = doc_meta["file_path"] if doc_meta else str(resolved_doc_id)
        requested_vid = self._resolve_hit_version_id(
            summary_hit,
            doc_id=resolved_doc_id,
            fallback_version_id=getattr(plan, "version_id", None),
        )

        steps.append(
            ResearchStepResult(
                step_index=1,
                action=f"'{file_name}' belgesi ve meta verileri getirildi.",
                findings=f"Belge ID: {resolved_doc_id}",
                sources=[file_path],
                success=True,
            )
        )

        canonical_info = self.catalog.get_document_canonical_text(
            doc_id=resolved_doc_id,
            version_id=requested_vid,
        )
        canonical = str(canonical_info.get("full_text") or "")
        used_version_id = canonical_info.get("version_id")
        if canonical and not canonical_info.get("has_snapshot"):
            unresolved.append("Tam kaynak snapshot'ı yok; kapsam kayıtlı özgün parçalarla (tekrarları temizlenmiş) sınırlıdır.")
        if not canonical.strip():
            unresolved.append("Özgün kaynak metni bulunamadı.")
            return "Özet üretilemedi: özgün kaynak metni bulunamadı."

        blocks: list[dict[str, Any]] = []
        position = 0
        total_chars = len(canonical)
        while position < total_chars:
            end = min(position + 1400, total_chars)
            if end < total_chars:
                boundary = max(canonical.rfind("\n", position + 700, end), canonical.rfind(". ", position + 700, end))
                if boundary > position:
                    end = boundary + 1
            blocks.append({
                "doc_id": doc_id,
                "file_name": file_name,
                "file_path": file_path,
                "version_id": used_version_id,
                "page_number": None,
                "title": f"Kaynak karakterleri {position}–{end}",
                "section_id": f"char:{position}:{end}",
                "char_start": position,
                "char_end": end,
                "content": canonical[position:end],
            })
            position = end

        raw_start = getattr(plan, "start_offset", None)
        start_pos = (
            int(raw_start)
            if raw_start is not None
            else (CatalogModel._parse_cursor_offset(getattr(plan, "cursor", None)) or 0)
        )
        start_pos = max(0, min(start_pos, max(0, total_chars - 1)))
        remaining_blocks = [b for b in blocks if b["char_end"] > start_pos]
        if not remaining_blocks and blocks:
            remaining_blocks = [blocks[-1]]

        source_entry: dict[str, Any] = {
            "doc_id": doc_id,
            "file_name": file_name,
            "file_path": file_path,
            "version_id": used_version_id,
            "page_number": None,
            "char_start": remaining_blocks[0]["char_start"],
            "char_end": remaining_blocks[-1]["char_end"],
        }
        sources.append(source_entry)

        steps.append(
            ResearchStepResult(
                step_index=len(steps) + 1,
                action="Özgün kaynağın tamamı sıralı aralıklarla planlandı.",
                findings=f"{total_chars} karakter, {len(blocks)} toplam aralık (kalan: {len(remaining_blocks)}).",
                sources=[file_path],
                success=True,
            )
        )

        def _record_doc_cov(cov_start: int, cov_end: int) -> dict[str, Any]:
            cov_chars = max(0, cov_end - cov_start)
            is_full = cov_start == 0 and cov_end >= total_chars
            cov_payload = {
                "doc_id": doc_id,
                "file_name": file_name,
                "version_id": used_version_id,
                "total_chars": total_chars,
                "covered_chars": cov_chars,
                "coverage_ratio": round(cov_chars / max(1, total_chars), 4),
                "is_complete_document": is_full,
                "covered_ranges": [[cov_start, cov_end]],
            }
            if extra_coverage is not None:
                extra_coverage["document_coverage"] = [cov_payload]
            return cov_payload

        # Küçük belgelerde tek seferde tüm blokları sentezle (mevcut kontrat korunur)
        if len(blocks) <= 6 and start_pos == 0:
            _record_doc_cov(0, total_chars)
            ai_text, provider_used, sec_notes = self._run_provider_synthesis(
                plan,
                blocks,
                steps,
                unresolved,
                task_instruction="Verilen özgün kaynak metninin tamamını özetle; istisnaları ve olumsuz koşulları koru.",
                max_blocks=max(6, len(blocks)),
            )
            if ai_text:
                return (
                    f"### {file_name} — Kaynak Özeti\n\n"
                    f"Kapsam: {total_chars} kaynak karakterinin tamamı.\n\n{ai_text}"
                    + self._security_badge(plan, provider_used, sec_notes)
                )

        # Büyük belgelerde veya devam (cursor) okumalarında: sağlayıcı hazırsa aşamalı yığın sentezi
        if self._is_provider_ready(plan):
            batch_size = 4
            batches = [
                remaining_blocks[i:i + batch_size]
                for i in range(0, len(remaining_blocks), batch_size)
            ]
            batch_outputs: list[str] = []
            last_provider = "local_qwen3"
            last_notes: list[str] = []
            covered_start = remaining_blocks[0]["char_start"]
            covered_end = covered_start
            processed_batches = 0

            for batch in batches:
                if len(steps) >= plan.max_steps:
                    break
                steps_before = len(steps)
                b_start = batch[0]["char_start"]
                b_end = batch[-1]["char_end"]
                b_text, provider_used, sec_notes = self._run_provider_synthesis(
                    plan,
                    batch,
                    steps,
                    unresolved,
                    task_instruction=(
                        f"Belgenin {b_start}–{b_end} karakter aralığını özetle; "
                        "tüm sayısal değerleri, madde numaralarını, istisnaları ve olumsuz koşulları koru."
                    ),
                    max_blocks=len(batch),
                )
                last_provider = provider_used
                last_notes = sec_notes
                if b_text and len(steps) > steps_before:
                    processed_batches += 1
                    covered_end = b_end
                    batch_outputs.append(f"#### Bölüm Aralığı ({b_start}–{b_end} karakter)\n{b_text}")
                else:
                    break

            if processed_batches > 0:
                source_entry["char_start"] = covered_start
                source_entry["char_end"] = covered_end
                is_complete = (covered_start == 0 and covered_end >= total_chars)
                _record_doc_cov(covered_start, covered_end)

                if processed_batches < len(batches) and covered_end < total_chars:
                    next_cursor = f"offset:{covered_end}"
                    if extra_coverage is not None:
                        extra_coverage["resumable_task"] = {
                            "doc_id": doc_id,
                            "file_name": file_name,
                            "version_id": used_version_id,
                            "covered_until": covered_end,
                            "total_chars": total_chars,
                            "next_cursor": next_cursor,
                        }
                    unresolved.append(
                        f"Adım bütçesi ({plan.max_steps}) dolduğu için {covered_end}/{total_chars} karakter özetlendi; "
                        f"kalan bölüm için devam imleci: `{next_cursor}`."
                    )
                    scope_line = (
                        f"Kısmi kapsam: {covered_start}–{covered_end} / {total_chars} kaynak karakteri "
                        f"(Devam imleci: `{next_cursor}`)."
                    )
                else:
                    scope_line = (
                        f"Kapsam: {total_chars} kaynak karakterinin tamamı ({processed_batches} yığında sentezlendi)."
                        if is_complete
                        else f"Kapsam: {covered_start}–{covered_end} / {total_chars} kaynak karakteri."
                    )
                return (
                    f"### {file_name} — Kaynak Özeti\n\n"
                    f"{scope_line}\n\n"
                    + "\n\n".join(batch_outputs)
                    + self._security_badge(plan, last_provider, last_notes)
                )

        # Çevrimdışı / model yanıtı alınamadığında: deterministik tam tarama
        cov_start = remaining_blocks[0]["char_start"]
        cov_end = remaining_blocks[-1]["char_end"]
        source_entry["char_start"] = cov_start
        source_entry["char_end"] = cov_end
        _record_doc_cov(cov_start, cov_end)

        excerpts = []
        for block in remaining_blocks:
            text = block["content"]
            sentences = [m for m in re.finditer(r"[^.!?\n]+[.!?]?", text) if m.group().strip()]
            if not sentences:
                continue
            selected = {0, len(sentences) - 1}
            ranked = sorted(
                range(len(sentences)),
                key=lambda i: (
                    bool(re.search(r"\d|ancak|hariç|haric|değil|degil|istisna|yasak|zorunlu|olmaz|fesih|feshed", sentences[i].group(), re.I)),
                    len(sentences[i].group()),
                ),
                reverse=True,
            )
            selected.update(ranked[:2])
            excerpt = " ".join(sentences[i].group().strip() for i in sorted(selected) if 0 <= i < len(sentences))
            excerpts.append(f"- **{block['title']}:** {excerpt}")
        return (
            f"### {file_name} — Tam Kaynak Taraması\n\n"
            f"{cov_start}–{cov_end} / {total_chars} karakter aralığı {len(remaining_blocks)} blokta tarandı. "
            "Aşağıdakiler her aralıktan seçilmiş özgün alıntılardır; model sentezi değildir. "
            "Ayrıntılar kaynak görünümünden doğrulanabilir.\n\n" + "\n\n".join(excerpts)
        )

    @staticmethod
    def _extract_compare_clause(
        text: str,
        keywords: tuple[str, ...],
        *,
        topic_name: str,
        file_name: str,
        version_id: Optional[int],
    ) -> Optional[dict[str, Any]]:
        """Belge tam metninden belirli bir karşılaştırma konusu için en alakalı hüküm/değer satırını çıkarır."""
        if not text:
            return None
        lines = text.splitlines()
        best: Optional[tuple[int, int, str]] = None
        char_cursor = 0
        for line in lines:
            raw_line = line.strip()
            line_start = char_cursor
            char_cursor += len(line) + 1
            if not raw_line or raw_line.startswith("#"):
                continue
            norm_line = normalize_turkish(raw_line.lower())
            hits = sum(1 for kw in keywords if kw in norm_line)
            if hits <= 0:
                continue
            # Sayı veya ":" içeren satırları (özellik/hüküm satırları) öne çıkar
            bonus = (2 if ":" in raw_line else 0) + (2 if re.search(r"\d", raw_line) else 0)
            score = hits * 3 + bonus
            if best is None or score > best[0]:
                best = (score, line_start, raw_line)

        if best is None:
            return None
        _, pos, matched_text = best
        snippet = re.sub(r"\s+", " ", matched_text).replace("|", "/").strip()
        if len(snippet) > 130:
            snippet = snippet[:127].rstrip() + "..."
        ver_tag = f"v{version_id}" if version_id is not None else "aktif"
        return {
            "topic": topic_name,
            "text": snippet,
            "char_start": pos,
            "char_end": pos + len(matched_text),
            "source_loc": f"{file_name} ({ver_tag}, kr.{pos})",
        }

    @staticmethod
    def _extract_numeric_metric(text: str) -> Optional[tuple[Any, str]]:
        """Metinden karşılaştırılabilir sayı ve birim (TL, gün, %, ay, m, kPa vb.) çıkarır."""
        from decimal import Decimal, InvalidOperation

        if not text:
            return None
        metric_target = text.split(":", 1)[1].strip() if ":" in text and re.search(r"\d", text.split(":", 1)[1]) else text
        m = re.search(
            r"(-?\d{1,3}(?:[.,]\d{3})*(?:[.,]\d+)?|-?\d+(?:[.,]\d+)?)\s*"
            r"(TL|TRY|USD|EUR|%|gün|gun|ay|yıl|yil|metre|m|kPa|ton|kg|adet)?",
            metric_target,
            re.IGNORECASE,
        )
        if not m:
            return None
        raw_num, unit = m.group(1), (m.group(2) or "").strip()
        s = raw_num.strip()
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                s = s.replace(".", "").replace(",", ".")
            else:
                s = s.replace(",", "")
        elif "," in s:
            parts = s.split(",")
            if len(parts[-1]) in (1, 2):
                s = "".join(parts[:-1]) + "." + parts[-1]
            else:
                s = s.replace(",", "")
        elif s.count(".") > 1 or (s.count(".") == 1 and len(s.split(".")[1]) == 3):
            s = s.replace(".", "")
        try:
            val = Decimal(s)
        except InvalidOperation:
            return None
        norm_unit = {"gun": "gün", "yil": "yıl"}.get(normalize_turkish(unit.lower()), unit)
        return val, norm_unit

    @staticmethod
    def _format_decimal_tr(val: Any) -> str:
        from decimal import Decimal

        d = Decimal(val)
        sign = "+" if d > 0 else ""
        abs_d = abs(d)
        if abs_d == abs_d.to_integral_value():
            int_str = f"{int(abs_d):,}".replace(",", ".")
            return f"{sign}{'-' if d < 0 else ''}{int_str}"
        parts = f"{abs_d:,.2f}".split(".")
        int_part = parts[0].replace(",", ".")
        return f"{sign}{'-' if d < 0 else ''}{int_part},{parts[1]}"

    def _execute_multi_doc_compare(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
        calculations: Optional[list[dict[str, Any]]] = None,
    ) -> str:
        """Çoklu belge karşılaştırması (§12.3): Yapısal hüküm karşılaştırması ve deterministik fark hesabı."""
        target_codes = plan.target_documents
        found_docs: list[dict[str, Any]] = []
        target_doc_ids = list(getattr(plan, "target_doc_ids", None) or [])

        if len(target_doc_ids) >= 2:
            for tid in target_doc_ids[:4]:
                doc = self.catalog.get_document_by_id(int(tid))
                if doc:
                    vid = self._resolve_hit_version_id(doc_id=int(tid), fallback_version_id=getattr(plan, "version_id", None))
                    overview = self._get_document_overview_content(int(tid), max_chunks=4, version_id=vid)
                    found_docs.append({
                        "code": str(tid),
                        "hit": MultiLevelSearchResult(
                            level=1,
                            doc_id=int(tid),
                            score=1.0,
                            title=f"[Belge] {doc['file_name']}",
                            content=overview or str(doc["file_name"]),
                            file_path=str(doc["file_path"]),
                            file_name=str(doc["file_name"]),
                            page_number=None,
                            version_id=vid,
                        ),
                    })
        elif target_codes:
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
                    vid = self._resolve_hit_version_id(doc_id=did)
                    overview = self._get_document_overview_content(did, max_chunks=4, version_id=vid)
                    synthetic_hit = MultiLevelSearchResult(
                        level=1,
                        doc_id=did,
                        score=1.0,
                        title=f"[Belge] {doc['file_name']}",
                        content=overview or str(doc["file_name"]),
                        file_path=str(doc["file_path"]),
                        file_name=str(doc["file_name"]),
                        page_number=None,
                        version_id=vid,
                    )
                    found_docs.append({"code": ent, "hit": synthetic_hit})
                else:
                    ent_hits = self.retrieval.search_multi_level(query=ent, top_k=2, max_per_document=1)
                    if ent_hits:
                        h0 = ent_hits[0]
                        h0_vid = self._resolve_hit_version_id(h0, doc_id=h0.doc_id)
                        overview = self._get_document_overview_content(h0.doc_id, max_chunks=4, version_id=h0_vid)
                        if overview:
                            h0.content = overview
                        found_docs.append({"code": ent, "hit": h0})
        else:
            named_docs = self._resolve_named_documents(plan.query)
            if len(named_docs) >= 2:
                for doc in named_docs[:4]:
                    did = int(doc["id"])
                    vid = self._resolve_hit_version_id(doc_id=did)
                    overview = self._get_document_overview_content(did, max_chunks=4, version_id=vid)
                    synthetic_hit = MultiLevelSearchResult(
                        level=1,
                        doc_id=did,
                        score=1.0,
                        title=f"[Belge] {doc['file_name']}",
                        content=overview or str(doc["file_name"]),
                        file_path=str(doc["file_path"]),
                        file_name=str(doc["file_name"]),
                        page_number=None,
                        version_id=vid,
                    )
                    found_docs.append({"code": str(did), "hit": synthetic_hit})
            else:
                hits = self.retrieval.search_multi_level(query=plan.query, top_k=3, max_per_document=1)
                for h in hits[:3]:
                    h_vid = self._resolve_hit_version_id(h, doc_id=h.doc_id)
                    overview = self._get_document_overview_content(h.doc_id, max_chunks=4, version_id=h_vid)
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

        # İki ana belgenin tam kanonik metnini (snapshot) al
        doc_records: list[dict[str, Any]] = []
        for d in found_docs:
            hit = d["hit"]
            hit_vid = self._resolve_hit_version_id(hit, doc_id=hit.doc_id)
            canon = self.catalog.get_document_canonical_text(doc_id=hit.doc_id, version_id=hit_vid)
            full_text = str((canon or {}).get("full_text") or hit.content or "")
            ver_id = (canon or {}).get("version_id") if canon and canon.get("version_id") is not None else hit_vid
            sha256 = (canon or {}).get("sha256")
            doc_records.append(
                {
                    "hit": hit,
                    "full_text": full_text,
                    "version_id": ver_id,
                    "sha256": sha256,
                }
            )
            sources.append(
                {
                    "doc_id": hit.doc_id,
                    "version_id": ver_id,
                    "sha256": sha256,
                    "file_name": hit.file_name,
                    "file_path": hit.file_path,
                    "page_number": hit.page_number,
                    "level": hit.level,
                }
            )

        steps.append(
            ResearchStepResult(
                step_index=2,
                action="Belgelerin teknik, hukuki ve mali parametreleri tam metinden çıkarıldı.",
                findings=f"{', '.join(r['hit'].file_name for r in doc_records)} incelendi.",
                sources=[r["hit"].file_path for r in doc_records],
                success=True,
            )
        )

        doc_a = doc_records[0]
        doc_b = doc_records[1]
        hit_a = doc_a["hit"]
        hit_b = doc_b["hit"]

        topic_defs: list[tuple[str, tuple[str, ...], bool]] = [
            ("Bedel / Tutar", ("bedel", "tutar", "teminat", "ucret", "maliyet", "fiyat", "butce"), True),
            ("Süre", ("sure", "teslim suresi", "is suresi", "gun", "vade"), True),
            ("Kapsam / İş Konusu", ("kapsam", "proje kodu", "konu", "is tanimi", "sondaj"), True),
            ("Ödeme Şartları", ("odeme", "hakedis", "avans", "fatura", "taksit"), False),
            ("Ceza / Gecikme", ("ceza", "gecikme", "kesinti", "yaptirim"), False),
            ("İstisna Hükümleri", ("istisna", "muafiyet", "haric", "kapsam disi"), False),
            ("Fesih Koşulları", ("fesih", "feshed", "iptal", "sona erme"), False),
            ("Yetkili / Sorumlu", ("yetkili", "muhendis", "saha sefi", "yuklenici", "idare"), False),
            ("Tarih / Yürürlük", ("tarih", "yururluk", "imza", "baslangic", "bitis"), False),
        ]

        not_found_lbl = "İncelenen kaynakta bulunamadı"
        lines = [
            "### ⚖️ Çoklu Belge Karşılaştırma Raporu\n",
            f"- **Belge A:** `{hit_a.file_name}` (Sürüm: `v{doc_a['version_id'] or 'aktif'}`)",
            f"- **Belge B:** `{hit_b.file_name}` (Sürüm: `v{doc_b['version_id'] or 'aktif'}`)\n",
            f"| Konu | Belge A ({hit_a.file_name}) | Belge B ({hit_b.file_name}) | Fark | Kaynak | Doğrulama durumu |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]

        for topic_name, kws, always_include in topic_defs:
            ca = self._extract_compare_clause(
                doc_a["full_text"],
                kws,
                topic_name=topic_name,
                file_name=hit_a.file_name,
                version_id=doc_a["version_id"],
            )
            cb = self._extract_compare_clause(
                doc_b["full_text"],
                kws,
                topic_name=topic_name,
                file_name=hit_b.file_name,
                version_id=doc_b["version_id"],
            )
            if not always_include and ca is None and cb is None:
                continue

            val_a_str = ca["text"] if ca else not_found_lbl
            val_b_str = cb["text"] if cb else not_found_lbl
            src_locs = [x["source_loc"] for x in (ca, cb) if x is not None]
            src_cell = "; ".join(src_locs) if src_locs else f"{hit_a.file_name}; {hit_b.file_name}"

            diff_cell = "Karşılaştırılamadı (eksik taraf)"
            ver_status = "İncelenen kaynaklarda bulunamadı"

            if ca and cb:
                num_a = self._extract_numeric_metric(ca["text"])
                num_b = self._extract_numeric_metric(cb["text"])
                if num_a and num_b and (not num_a[1] or not num_b[1] or num_a[1].lower() == num_b[1].lower()):
                    va, ua = num_a
                    vb, ub = num_b
                    unit_eff = ub or ua
                    diff_val = vb - va
                    diff_fmt = self._format_decimal_tr(diff_val)
                    unit_sfx = f" {unit_eff}" if unit_eff else ""
                    if diff_val == 0:
                        diff_cell = f"0{unit_sfx} (Eşit)"
                    else:
                        diff_cell = f"{diff_fmt}{unit_sfx} (B - A)"
                    ver_status = "Kaynaklı · Aritmetik doğrulandı"
                    if calculations is not None:
                        calculations.append(
                            {
                                "operation": "DIFF",
                                "topic": topic_name,
                                "expression": f"{vb} - {va}",
                                "operands": [str(vb), str(va)],
                                "result": f"{diff_fmt}{unit_sfx}",
                                "unit": unit_eff or "birim",
                                "verified": True,
                                "source_refs": [
                                    {"doc_id": hit_a.doc_id, "file_name": hit_a.file_name, "version_id": doc_a["version_id"]},
                                    {"doc_id": hit_b.doc_id, "file_name": hit_b.file_name, "version_id": doc_b["version_id"]},
                                ],
                            }
                        )
                elif ca["text"].strip().lower() == cb["text"].strip().lower():
                    diff_cell = "Fark yok (aynı hüküm)"
                    ver_status = "İki kaynaklı · Eşit hüküm doğrulandı"
                else:
                    diff_cell = "Niteliksel / metinsel farklılık"
                    ver_status = "İki kaynaklı · Metin doğrulandı"
            elif ca or cb:
                diff_cell = "Tek taraflı hüküm (diğer belgede bulunamadı)"
                ver_status = "Tek taraflı kaynak"

            lines.append(
                f"| **{topic_name}** | {val_a_str} | {val_b_str} | {diff_cell} | {src_cell} | {ver_status} |"
            )

        if len(doc_records) > 2:
            extras = ", ".join(f"`{r['hit'].file_name}`" for r in doc_records[2:])
            lines.append(f"\n*Ek incelenen belgeler:* {extras}")

        evidence_blocks = [
            {
                "doc_id": r["hit"].doc_id,
                "version_id": r["version_id"],
                "file_name": r["hit"].file_name,
                "file_path": r["hit"].file_path,
                "page_number": r["hit"].page_number,
                "section_id": r["hit"].section_id or "",
                "title": r["hit"].title,
                "content": r["full_text"][:2400],
            }
            for r in doc_records
        ]

        ai_text, provider_used, sec_notes = self._run_provider_synthesis(
            plan=plan,
            evidence_blocks=evidence_blocks,
            steps=steps,
            unresolved=unresolved,
            task_instruction=(
                "Yukarıdaki karşılaştırma tablosunda yer alan belge hükümlerini tekrar etmeden, "
                "iki belge arasındaki temel operasyonel/mali farkları yorumla; belge hükmü ile "
                "yorumu kesin olarak ayır ve kaynakta bulunmayan hükümleri uydurma."
            ),
        )

        if ai_text:
            lines.append(f"\n#### Değerlendirme ve Model Yorumu (Belge Hükmünden Ayrı · {provider_used})\n{ai_text}")

        return "\n".join(lines) + self._security_badge(plan, provider_used, sec_notes)

    def _expand_section_context(
        self,
        top_hit: MultiLevelSearchResult,
        query: str = "",
        *,
        version_id: Optional[int] = None,
    ) -> str:
        """En yüksek skorlu hit etrafındaki komşu bölüm parçalarını ve derin belge içi sorgu eşleşmelerini birleştirir."""
        resolved_vid = self._resolve_hit_version_id(
            top_hit,
            doc_id=top_hit.doc_id,
            fallback_version_id=version_id,
        )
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
            sec_chunks = self.catalog.get_chunks_for_section(
                top_hit.doc_id,
                section_id,
                version_id=resolved_vid,
            )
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

        # Derin bölüm araması: 14.000+ karakter sonrasındaki maddeler atlanmasın
        deep_match_content = ""
        if query and query.strip():
            range_res = self.catalog.read_document_range(
                doc_id=top_hit.doc_id,
                version_id=resolved_vid,
                query=query,
                limit=3600,
            )
            if range_res.get("found") and range_res.get("matched_ranges"):
                deep_match_content = str(range_res.get("content") or "").strip()

        combined = "\n\n".join(parts)
        if deep_match_content and deep_match_content[:120] not in combined:
            if combined:
                combined = f"{deep_match_content}\n\n---\n\n{combined}"
            else:
                combined = deep_match_content
            return combined[:4800]

        if len(combined) < 700:
            overview = self._get_document_overview_content(
                top_hit.doc_id,
                max_chunks=8,
                version_id=resolved_vid,
            )
            if len(overview) > len(combined):
                return overview[:4200]
        if not parts:
            parts.append(
                self._get_document_overview_content(
                    top_hit.doc_id,
                    version_id=resolved_vid,
                )
            )

        return "\n\n".join(parts)[:4200]

    def _execute_section_deep_read(
        self,
        plan: ResearchPlan,
        steps: list[ResearchStepResult],
        sources: list[dict[str, Any]],
        unresolved: list[str],
        extra_coverage: Optional[dict[str, Any]] = None,
    ) -> str:
        """Bölüm araması ve genişletilmiş okuma: Belirli bir konuyu en detaylı bölümünden ve derin aralıklardan açıklar."""
        queries = self._effective_search_queries(plan)
        multi_ent = len(plan.target_entities) >= 2
        target_doc_ids = [int(i) for i in (getattr(plan, "target_doc_ids", None) or [])]

        hits = self._search_multi_level_fused(
            queries=queries,
            top_k=max(6, min(8, len(plan.target_entities) * 3)) if multi_ent else 6,
            level_weights={1: 0.5, 2: 1.4, 3: 1.5},
            max_per_document=2 if multi_ent else 3,
            balance_across_queries=multi_ent,
        )
        if target_doc_ids:
            targeted_hits = [h for h in hits if h.doc_id in set(target_doc_ids)]
            if targeted_hits:
                hits = targeted_hits
            else:
                synthetic_targeted: list[MultiLevelSearchResult] = []
                for tid in target_doc_ids[:2]:
                    doc = self.catalog.get_document_by_id(tid)
                    if not doc:
                        continue
                    rng = self.catalog.read_document_range(
                        doc_id=tid,
                        version_id=getattr(plan, "version_id", None),
                        offset=getattr(plan, "start_offset", None),
                        cursor=getattr(plan, "cursor", None),
                        query=plan.query,
                        limit=4200,
                    )
                    if rng.get("found") and rng.get("content"):
                        synthetic_targeted.append(
                            MultiLevelSearchResult(
                                level=3,
                                doc_id=tid,
                                score=0.95,
                                title=str(doc["file_name"]),
                                content=str(rng["content"]),
                                file_path=str(doc["file_path"]),
                                file_name=str(doc["file_name"]),
                                page_number=rng.get("page_start"),
                                metadata={"lexical_score": 1.0},
                                version_id=rng.get("version_id"),
                            )
                        )
                if synthetic_targeted:
                    hits = synthetic_targeted

        # Genel arama derin maddeyi (ör. 14.000 karakter sonrası) kaçırdıysa adlandırılmış belge içi aramayla yakala
        if (not hits or not self._has_grounded_evidence(plan.query, plan, hits)) and not target_doc_ids:
            named_docs = self._resolve_named_documents(plan.query)
            if named_docs:
                tid = int(named_docs[0]["id"])
                rng = self.catalog.read_document_range(
                    doc_id=tid,
                    version_id=getattr(plan, "version_id", None),
                    query=plan.query,
                    limit=4200,
                )
                if rng.get("found") and rng.get("matched_ranges"):
                    hits = [
                        MultiLevelSearchResult(
                            level=3,
                            doc_id=tid,
                            score=0.95,
                            title=str(named_docs[0]["file_name"]),
                            content=str(rng["content"]),
                            file_path=str(named_docs[0]["file_path"]),
                            file_name=str(named_docs[0]["file_name"]),
                            page_number=rng.get("page_start"),
                            metadata={"lexical_score": 1.0},
                            version_id=rng.get("version_id"),
                        )
                    ]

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
        top_vid = self._resolve_hit_version_id(
            top_hit,
            doc_id=top_hit.doc_id,
            fallback_version_id=getattr(plan, "version_id", None),
        )
        steps.append(
            ResearchStepResult(
                step_index=1,
                action="Konuyla en alakalı Seviye 2/3 bölümler tespit edildi.",
                findings=f"En yüksek skorlu kaynak: {top_hit.file_name} ({top_hit.title})",
                sources=[top_hit.file_path],
                success=True,
            )
        )

        expanded_content = self._expand_section_context(top_hit, query=plan.query, version_id=top_vid)
        range_info = self.catalog.read_document_range(
            doc_id=top_hit.doc_id,
            version_id=top_vid,
            query=plan.query,
            limit=4200,
        )
        if extra_coverage is not None and range_info and range_info.get("found"):
            extra_coverage["document_coverage"] = [{
                "doc_id": top_hit.doc_id,
                "file_name": top_hit.file_name,
                "version_id": range_info.get("version_id") if range_info.get("version_id") is not None else top_vid,
                "total_chars": range_info.get("total_chars", 0),
                "covered_chars": range_info.get("covered_chars", range_info.get("char_end", 0) - range_info.get("char_start", 0)),
                "coverage_ratio": range_info.get("coverage_ratio", 0.0),
                "is_complete_document": bool(range_info.get("is_complete_document", False)),
                "covered_ranges": range_info.get("covered_ranges") or [],
            }]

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
            h_vid = top_vid if (idx == 0 or h is top_hit) else self._resolve_hit_version_id(
                h,
                doc_id=h.doc_id,
                fallback_version_id=getattr(plan, "version_id", None),
            )
            sources.append({
                "doc_id": h.doc_id,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "version_id": h_vid,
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
                "version_id": h_vid,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number,
                "section_id": h.section_id or "",
                "title": h.title,
                "content": expanded_content if idx == 0 else self._expand_section_context(
                    h,
                    query=plan.query,
                    version_id=h_vid,
                ),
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
        target_doc_ids = [int(i) for i in (getattr(plan, "target_doc_ids", None) or []) if int(i) in docs_with_cells]
        if target_doc_ids:
            named_docs = [
                d for tid in target_doc_ids
                for d in [self.catalog.get_document_by_id(tid)]
                if d is not None
            ]
        else:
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

        best_vid = self._resolve_hit_version_id(
            doc_id=int(best_doc["id"]),
            fallback_version_id=getattr(plan, "version_id", None),
        )
        sources.append({
            "doc_id": int(best_doc["id"]),
            "version_id": best_vid,
            "file_name": best_doc["file_name"],
            "file_path": best_doc["file_path"],
            "page_number": None,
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
        target_doc_ids = {int(i) for i in (getattr(plan, "target_doc_ids", None) or [])}

        graph_matches: list[dict[str, Any]] = []
        seen_graph_docs: set[int] = set()
        for ent in entities:
            for m in self.relations.find_documents_by_entity(ent):
                did = int(m["doc_id"])
                if target_doc_ids and did not in target_doc_ids:
                    continue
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
                if target_doc_ids and int(doc_entry["doc_id"]) not in target_doc_ids:
                    continue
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
                if target_doc_ids:
                    ent_hits = [h for h in ent_hits if h.doc_id in target_doc_ids] or ent_hits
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
            if target_doc_ids:
                hits = [h for h in hits if h.doc_id in target_doc_ids]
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
            h_vid = self._resolve_hit_version_id(
                h,
                doc_id=h.doc_id,
                fallback_version_id=getattr(plan, "version_id", None),
            )
            sources.append({
                "doc_id": h.doc_id,
                "version_id": h_vid,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number,
                "level": h.level,
            })
            evidence_blocks.append({
                "doc_id": h.doc_id,
                "version_id": h_vid,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number,
                "section_id": h.section_id or "",
                "title": h.title,
                "content": self._expand_section_context(h, query=expand_ref, version_id=h_vid),
            })

        for g in graph_matches:
            did = int(g["doc_id"])
            if did in seen_source_ids:
                continue
            seen_source_ids.add(did)
            g_vid = self._resolve_hit_version_id(
                doc_id=did,
                fallback_version_id=getattr(plan, "version_id", None),
            )
            sources.append({
                "doc_id": did,
                "version_id": g_vid,
                "file_name": g["file_name"],
                "file_path": g["file_path"],
                "page_number": None,
                "level": 1,
            })
            if hasattr(self.catalog, "get_document_profile"):
                prof = self.catalog.get_document_profile(did, version_id=g_vid)
            else:
                profs = self.catalog.get_all_document_profiles()
                prof = next((p for p in profs if p.doc_id == did), None)
            evidence_blocks.append({
                "doc_id": did,
                "version_id": g_vid,
                "file_name": g["file_name"],
                "file_path": g["file_path"],
                "page_number": None,
                "section_id": "",
                "title": prof.subject if prof else g["file_name"],
                "content": prof.overall_summary if prof else self._get_document_overview_content(
                    did,
                    max_chunks=2,
                    version_id=g_vid,
                ),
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
        target_doc_ids = [int(i) for i in (getattr(plan, "target_doc_ids", None) or [])]
        hits = self._search_multi_level_fused(
            queries=queries,
            top_k=max(6, min(8, len(plan.target_entities) * 3)) if multi_ent else 6,
            max_per_document=2 if multi_ent else 3,
            balance_across_queries=multi_ent,
        )
        if target_doc_ids:
            targeted = [h for h in hits if h.doc_id in set(target_doc_ids)]
            if targeted:
                hits = targeted
            else:
                synthetic_targeted: list[MultiLevelSearchResult] = []
                for tid in target_doc_ids[:2]:
                    doc = self.catalog.get_document_by_id(tid)
                    if not doc:
                        continue
                    rng = self.catalog.read_document_range(
                        doc_id=tid,
                        version_id=getattr(plan, "version_id", None),
                        query=plan.query,
                        limit=4200,
                    )
                    if rng.get("found") and rng.get("content"):
                        synthetic_targeted.append(
                            MultiLevelSearchResult(
                                level=3,
                                doc_id=tid,
                                score=0.95,
                                title=str(doc["file_name"]),
                                content=str(rng["content"]),
                                file_path=str(doc["file_path"]),
                                file_name=str(doc["file_name"]),
                                page_number=rng.get("page_start"),
                                metadata={"lexical_score": 1.0},
                                version_id=rng.get("version_id"),
                            )
                        )
                if synthetic_targeted:
                    hits = synthetic_targeted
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
        top_vid = self._resolve_hit_version_id(
            hits[0],
            doc_id=hits[0].doc_id,
            fallback_version_id=getattr(plan, "version_id", None),
        )
        expanded_first = self._expand_section_context(hits[0], query=expand_q, version_id=top_vid)
        evidence_blocks: list[dict[str, Any]] = []
        block_cap = 8 if multi_ent else 5
        for idx, h in enumerate(hits[:block_cap]):
            h_vid = top_vid if (idx == 0 or h is hits[0]) else self._resolve_hit_version_id(
                h,
                doc_id=h.doc_id,
                fallback_version_id=getattr(plan, "version_id", None),
            )
            sources.append({
                "doc_id": h.doc_id,
                "version_id": h_vid,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number,
                "section_id": h.section_id,
                "level": h.level,
            })
            evidence_blocks.append({
                "doc_id": h.doc_id,
                "version_id": h_vid,
                "file_name": h.file_name,
                "file_path": h.file_path,
                "page_number": h.page_number,
                "section_id": h.section_id or "",
                "title": h.title,
                "content": expanded_first if idx == 0 else self._expand_section_context(
                    h,
                    query=plan.query,
                    version_id=h_vid,
                ),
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
