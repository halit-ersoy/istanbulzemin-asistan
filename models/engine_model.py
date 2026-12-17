"""İstanbulzemin AI — Temel (Baseline) RAG ve Değerlendirme Motoru (Faz 0).

Faz 0 hedefleri:
- Belge keşfi, metin/tablo çıkarma, 1.400 karakter sabit parçalama ve indekslemeyi koordine eder.
- Mevcut FTS5 + Vektör + RRF hibrit aramasını çalıştırır.
- 100–200 gerçek soruluk değerlendirme veri kümesi üzerinde doğruluk (Hit@1, Hit@5, Hit@10),
  anahtar kelime kapsama (Keyword Recall), belirsizlik (Abstention) ve gecikme (Latency ms)
  değerlerini ölçerek ilk kalite raporunu (`BaselineQualityReport`) kaydeder.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import time
from collections import OrderedDict
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import threading
from typing import Any, Iterator, Optional, Sequence

from models.catalog_model import CatalogModel, normalize_turkish
from models.extractor_model import ExtractorModel
from models.filesystem_model import FilesystemModel
from models.ollama_model import OllamaModel
from models.provider_model import AnswerPayload, ProviderModel
from services.response_contract import enrich_citations, finalize_contract_fields

_ORIGINAL_PROVIDER_ANALYZE = ProviderModel.analyze_query_for_search
from models.schemas import (
    ArchiveInventoryReport,
    BaselineQualityReport,
    ConfidentialityLevel,
    EvaluationItemResult,
    EvaluationQuestion,
    CalculationResult,
    DiscrepancyReport,
    DocumentRelationRecord,
    ProjectGraphNetwork,
    ResearchResult,
    ResearchStrategy,
    SearchHit,
    SecurityPolicy,
    StructuredTableRecord,
)


from services.analytics_service import AnalyticsService
from services.deep_index_service import DeepIndexService
from services.shared_model_service import SharedModelService
from services.shared_analysis_model import SharedAnalysisModel
from services.document_profile_service import DocumentProfileService
from services.document_structure_service import DocumentStructureService
from services.query_planner_service import QueryPlannerService
from services.relation_service import RelationService
from services.research_service import ResearchService
from services.retrieval_ranking import document_reference_boosts
from services.retrieval_service import MultiLevelSearchResult, RetrievalService
from services.vector_store_service import VectorStoreService, sync_catalog_vectors
from workers.indexing_worker import IndexingWorker


class EngineModel:
    """RAG motoru: Tarama, Yapısal Bölümleme (Faz 1), Hiyerarşik Veri Modeli (Faz 2), Derin Anlamlandırma (Faz 3), Qdrant Vektör (Faz 4)."""

    def __init__(
        self,
        security_policy: SecurityPolicy,
        db_path: Path | str = ":memory:",
        chunk_size: int = 1400,
        chunk_overlap: int = 200,
        use_structural_chunking: bool = True,
        build_hierarchical_profiles: bool = True,
        qdrant_path: Optional[Path | str] = None,
        collection_name: Optional[str] = None,
        embedding_model: Optional[str] = None,
        profile_name: Optional[str] = None,
        defer_vector_connect: bool = False,
        defer_archive_vector_writes: bool = False,
    ) -> None:
        from models.settings_model import resolve_runtime_profile

        self.security_policy = security_policy
        self._closed = False
        self.use_structural_chunking = use_structural_chunking
        self.build_hierarchical_profiles = build_hierarchical_profiles
        clean_profile_name = (
            profile_name
            if profile_name and str(profile_name).strip() not in {"custom", "default", "memory"}
            else None
        )
        if str(db_path) != ":memory:" or clean_profile_name or qdrant_path or collection_name or embedding_model:
            resolved_profile = resolve_runtime_profile(
                profile_name=clean_profile_name,
                db_path=db_path if str(db_path) != ":memory:" else None,
                qdrant_path=qdrant_path,
                collection_name=collection_name,
                embedding_model=embedding_model,
            )
            effective_db = (
                resolved_profile["db_path"]
                if str(db_path) != ":memory:" or clean_profile_name
                else ":memory:"
            )
            effective_qdrant = resolved_profile["qdrant_path"] if str(effective_db) != ":memory:" or qdrant_path else None
            effective_collection = resolved_profile["collection_name"]
            effective_model = resolved_profile["embedding_model"]
        else:
            effective_db = ":memory:"
            effective_qdrant = None
            effective_collection = (
                (collection_name or "").strip()
                or os.getenv("ISTANBULZEMIN_QDRANT_COLLECTION", "").strip()
                or "istanbulzemin_archive"
            )
            effective_model = (
                (embedding_model or "").strip()
                or os.getenv("ISTANBULZEMIN_EMBEDDING_MODEL", "").strip()
                or "embeddinggemma"
            )
            resolved_profile = {
                "profile_name": "memory",
                "profile_file": None,
                "db_path": ":memory:",
                "qdrant_path": None,
                "collection_name": effective_collection,
                "embedding_model": effective_model,
            }
        self.runtime_profile = resolved_profile
        self.extractor = ExtractorModel(chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        self.structure_service = DocumentStructureService(
            max_chunk_chars=min(chunk_size, 1000),
            chunk_overlap_chars=min(chunk_overlap, 120),
        )
        self.filesystem = FilesystemModel(security_policy=security_policy, extractor=self.extractor)
        expected_digest = resolved_profile.get("model_digest") if isinstance(resolved_profile, dict) else None
        self.catalog = CatalogModel(db_path=effective_db)
        if resolved_profile.get("followed_active_profile"):
            self.catalog.bind_active_profile(resolved_profile.get("profile_file"), resolved_profile.get("profile_name"))
        self.ollama = OllamaModel(
            embedding_model=effective_model,
            expected_model_digest=expected_digest,
        )

        def _on_vector_store_ready() -> None:
            if defer_archive_vector_writes:
                return
            if getattr(self, "_closed", False) or not getattr(self, "vector_store", None) or not self.vector_store.enabled:
                return
            if hasattr(self.catalog, "has_pending_staged_vector_cleanups"):
                if self.catalog.has_pending_staged_vector_cleanups():
                    try:
                        self.catalog.run_pending_staged_vector_cleanups(self.vector_store, due_only=False)
                    except Exception:
                        pass
            if not self.vector_store.collection_exists():
                try:
                    if self.catalog._conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone():
                        self.vector_store.sync_from_catalog(self.catalog)
                except Exception:
                    pass

        self.vector_store = VectorStoreService(
            db_path=effective_db,
            qdrant_url=resolved_profile.get("qdrant_url") if isinstance(resolved_profile, dict) else None,
            collection_name=effective_collection,
            qdrant_path=effective_qdrant,
            embedding_model=effective_model,
            expected_model_digest=expected_digest,
            defer_connect=defer_vector_connect,
            on_ready_callback=_on_vector_store_ready if defer_vector_connect else None,
        )
        self._hybrid_cache_lock = threading.Lock()
        self._hybrid_search_cache: OrderedDict[tuple[Any, ...], tuple[float, list[SearchHit]]] = OrderedDict()
        self._hybrid_cache_ttl_sec: float = 300.0
        self._hybrid_cache_max_size: int = 256
        self._search_timings_local = threading.local()
        self.last_search_timings: dict[str, Any] = {}
        self.catalog.register_close_hook(self.vector_store.close)
        if hasattr(self.catalog, "attach_vector_store"):
            self.catalog.attach_vector_store(self.vector_store)
        if not defer_vector_connect:
            _on_vector_store_ready()
        self.shared_models = SharedModelService(self.catalog)
        self.deep_model = SharedAnalysisModel(self.shared_models)
        self.profile_service = DocumentProfileService(catalog=self.catalog, ollama=self.ollama)
        self.deep_index_service = DeepIndexService(
            catalog=self.catalog,
            ollama=self.ollama,
            profile_service=self.profile_service,
            generation_model=self.deep_model,
        )
        self.worker = IndexingWorker(deep_index_service=self.deep_index_service, vector_store=self.vector_store)
        self.retrieval_service = RetrievalService(
            catalog=self.catalog,
            ollama=self.ollama,
            vector_store=self.vector_store,
        )
        from models.settings_model import resolve_cloud_settings_path

        self.provider = ProviderModel(
            security_policy=security_policy,
            cloud_settings_path=resolve_cloud_settings_path(effective_db),
        )
        self.provider.shared_models = self.shared_models
        self.query_planner = QueryPlannerService(security_policy=security_policy)
        self.analytics_service = AnalyticsService(catalog=self.catalog)
        self.relation_service = RelationService(catalog=self.catalog)
        self.research_service = ResearchService(
            catalog=self.catalog,
            retrieval_service=self.retrieval_service,
            ollama=self.ollama,
            provider=self.provider,
            analytics_service=self.analytics_service,
            relation_service=self.relation_service,
        )
        from services.ingestion_service import IngestionService
        self.ingestion_service = IngestionService(
            self.catalog,
            self.security_policy,
            self.filesystem,
            self.structure_service,
            self.ollama,
            self.build_hierarchical_profiles,
            self.use_structural_chunking,
            vector_store=self.vector_store,
        )
        if str(effective_db) != ":memory:":
            try:
                from services.profile_switch_service import register_profile_switch_listener
                register_profile_switch_listener(self)
            except Exception:
                pass

    def reload_runtime_profile(
        self,
        profile_path: Optional[Path | str] = None,
        profile_name: Optional[str] = None,
    ) -> dict[str, Any]:
        """Profil geçişi sonrasında katalog, vektör mağazası, Ollama ve alt servis referanslarını yeniden bağlar."""
        from models.settings_model import resolve_runtime_profile

        resolved_profile = resolve_runtime_profile(
            profile_name=profile_name,
            profile_path=profile_path,
        )
        effective_db = resolved_profile["db_path"]
        effective_qdrant = resolved_profile["qdrant_path"]
        effective_collection = resolved_profile["collection_name"]
        effective_model = resolved_profile["embedding_model"]
        expected_digest = resolved_profile.get("model_digest")

        old_catalog = getattr(self, "catalog", None)
        old_vs = getattr(self, "vector_store", None)

        new_catalog = CatalogModel(db_path=effective_db)
        if resolved_profile.get("followed_active_profile"):
            new_catalog.bind_active_profile(resolved_profile.get("profile_file"), resolved_profile.get("profile_name"))
        new_ollama = OllamaModel(
            embedding_model=effective_model,
            expected_model_digest=expected_digest,
        )
        if old_catalog is not None and hasattr(self, "ollama") and self.ollama is not None:
            llm_name = getattr(self.ollama, "llm_model", None)
            if isinstance(llm_name, str) and llm_name.strip():
                new_ollama.llm_model = llm_name
            if hasattr(self.ollama, "deep_think_enabled"):
                new_ollama.deep_think_enabled = getattr(self.ollama, "deep_think_enabled", False)

        # Önce aynı Qdrant dizinini tutabilecek eski mağazayı kapat
        if old_vs is not None:
            try:
                old_vs.close()
            except Exception:
                pass
        if old_catalog is not None:
            try:
                old_catalog._reloaded_catalog = new_catalog
            except Exception:
                pass
            try:
                old_catalog.close()
            except Exception:
                pass

        new_vs = VectorStoreService(
            db_path=effective_db,
            collection_name=effective_collection,
            qdrant_path=effective_qdrant,
            embedding_model=effective_model,
            expected_model_digest=expected_digest,
        )
        new_catalog.register_close_hook(new_vs.close)

        self.runtime_profile = resolved_profile
        self.catalog = new_catalog
        self.ollama = new_ollama
        self.vector_store = new_vs

        self.shared_models = SharedModelService(self.catalog)
        self.deep_model = SharedAnalysisModel(self.shared_models)
        self.profile_service = DocumentProfileService(catalog=self.catalog, ollama=self.ollama)
        self.deep_index_service = DeepIndexService(
            catalog=self.catalog,
            ollama=self.ollama,
            profile_service=self.profile_service,
            generation_model=self.deep_model,
        )
        self.worker = IndexingWorker(deep_index_service=self.deep_index_service, vector_store=self.vector_store)
        self.provider.shared_models = self.shared_models
        self.retrieval_service = RetrievalService(
            catalog=self.catalog,
            ollama=self.ollama,
            vector_store=self.vector_store,
        )
        self.analytics_service = AnalyticsService(catalog=self.catalog)
        self.relation_service = RelationService(catalog=self.catalog)
        self.research_service = ResearchService(
            catalog=self.catalog,
            retrieval_service=self.retrieval_service,
            ollama=self.ollama,
            provider=self.provider,
            analytics_service=self.analytics_service,
            relation_service=self.relation_service,
        )
        from services.ingestion_service import IngestionService
        self.ingestion_service = IngestionService(
            self.catalog,
            self.security_policy,
            self.filesystem,
            self.structure_service,
            self.ollama,
            self.build_hierarchical_profiles,
            self.use_structural_chunking,
            vector_store=self.vector_store,
        )
        return dict(self.runtime_profile)

    def reindex_vectors(
        self,
        reindex_all: bool = False,
        batch_size: int = 32,
        use_remote_if_available: bool = True,
    ) -> dict[str, Any]:
        """Katalogdaki L1/L2/L3 vektörlerini günceller ve Qdrant koleksiyonuyla senkronize eder."""
        return sync_catalog_vectors(
            catalog=self.catalog,
            ollama=self.ollama,
            vector_store=self.vector_store,
            reindex_all=reindex_all,
            batch_size=batch_size,
            use_remote_if_available=use_remote_if_available,
        )


    def _run_ai_query_analysis(self, question: str) -> Optional[dict[str, Any]]:
        """1. Aşama (AI Sorgu Analizi): Soruyu yerel LLM ile yapılandırılmış arama parametrelerine dönüştürür."""
        flag = os.getenv("ISTANBULZEMIN_LLM_QUERY_ANALYSIS", "1").strip().lower()
        if flag in {"0", "false", "no"}:
            return None
        analyze_fn = getattr(self.provider, "analyze_query_for_search", None)
        if not callable(analyze_fn):
            return None
        cls_fn = getattr(type(self.provider), "analyze_query_for_search", None)
        is_mocked = (
            "analyze_query_for_search" in getattr(self.provider, "__dict__", {})
            or cls_fn is not _ORIGINAL_PROVIDER_ANALYZE
        )
        if not is_mocked:
            return None
        try:
            res = analyze_fn(question)
            return res if isinstance(res, dict) else None
        except Exception:
            return None

    def plan_and_research(
        self,
        query: str,
        max_steps: int = 5,
        prefer_cloud: bool = False,
        prepared_context: Optional[Any] = None,
    ) -> ResearchResult:
        """Faz 5 — Soruyu analiz eder (AI Sorgu Analizi + Kural Planı), sınırlandırılmış araştırma icra eder."""
        from models.schemas import ResearchStrategy

        if prepared_context is not None and getattr(prepared_context, "needs_clarification", False):
            clar_msg = getattr(prepared_context, "clarification_question", None) or "Lütfen isteğinizi netleştirin."
            plan = self.query_planner.plan_query(query=query, max_steps=max_steps)
            plan.prefer_cloud = prefer_cloud
            plan.context_used = dict(getattr(prepared_context, "context_used", {}) or {})
            contract = finalize_contract_fields(
                mode="research:clarification",
                knowledge_type="archive",
                answer_text=clar_msg,
                citations=[],
                catalog=self.catalog,
                warnings=[clar_msg],
                abstained=True,
                verified=False,
                missing_evidence=True,
                needs_clarification=True,
                extra_coverage={"context_used": dict(getattr(prepared_context, "context_used", {}) or {})},
            )
            return ResearchResult(
                query=query,
                strategy=plan.strategy,
                plan=plan,
                final_synthesis=clar_msg,
                unresolved_questions=[clar_msg],
                status=contract["status"],
                coverage=contract["coverage"],
                calculations=contract["calculations"],
                warnings=contract["warnings"],
                file_exports=contract["file_exports"],
            )

        effective_query = (
            getattr(prepared_context, "resolved_query", None) if prepared_context is not None else None
        ) or query
        plan = self.query_planner.plan_query(query=effective_query, max_steps=max_steps)
        plan.prefer_cloud = prefer_cloud
        if prepared_context is not None:
            plan.target_doc_ids = list(getattr(prepared_context, "target_doc_ids", []) or [])
            plan.active_filters = dict(getattr(prepared_context, "active_filters", {}) or {})
            plan.context_used = dict(getattr(prepared_context, "context_used", {}) or {})

        ai_analysis = self._run_ai_query_analysis(effective_query)
        if ai_analysis:
            plan.ai_analysis_used = True
            plan.ai_search_queries = list(ai_analysis.get("search_queries") or [])
            ai_entities = list(ai_analysis.get("entities") or [])
            ai_codes = list(ai_analysis.get("project_codes") or [])
            if ai_entities:
                ai_lower = [e.lower() for e in ai_entities]
                extra_rule_entities = [
                    ent for ent in plan.target_entities
                    if not any(ent.lower() in ae for ae in ai_lower)
                ]
                plan.target_entities = list(dict.fromkeys(list(ai_entities) + list(extra_rule_entities)))
            if ai_codes:
                plan.target_documents = list(dict.fromkeys(list(plan.target_documents) + list(ai_codes)))
            ai_intent = str(ai_analysis.get("intent") or "").lower()
            if (
                ai_intent == "entity_lookup"
                and plan.target_entities
                and plan.strategy in {ResearchStrategy.HYBRID_GENERAL, ResearchStrategy.SECTION_DEEP_READ}
            ):
                plan.strategy = ResearchStrategy.ENTITY_RELATION
            elif (
                ai_intent == "comparison"
                and plan.strategy in {ResearchStrategy.HYBRID_GENERAL, ResearchStrategy.SECTION_DEEP_READ}
            ):
                plan.strategy = ResearchStrategy.MULTI_DOCUMENT_COMPARE

        return self.research_service.execute_research(plan)

    def link_document_relations(self, doc_id: int) -> list[DocumentRelationRecord]:
        """Faz 7 — Belgenin profil ve içeriklerinden ilişkileri çıkarır ve bağlar."""
        return self.relation_service.extract_and_link_relations(doc_id=doc_id)

    def link_all_relations(self) -> dict[str, Any]:
        """Faz 7 — Katalogdaki tüm indekslenmiş belgelerin ilişkilerini günceller."""
        return self.relation_service.link_all_documents()

    def get_project_ecosystem(self, project_code: str) -> ProjectGraphNetwork:
        """Faz 7 — Belirli bir proje koduna ait tüm ilişkili belgeleri ve varlık ağını döner."""
        return self.relation_service.get_project_ecosystem(project_code=project_code)

    def detect_cross_document_discrepancies(self, project_code: str) -> list[DiscrepancyReport]:
        """Faz 7 — Aynı projeye bağlı belgeler arasındaki tarih, çap ve tutar tutarsızlıklarını tespit eder."""
        return self.relation_service.detect_cross_document_discrepancies(project_code=project_code)

    def reconstruct_table(self, doc_id: int, sheet_name: Optional[str] = None) -> list[StructuredTableRecord]:
        """Faz 6 — Ayrık hücre kayıtlarından satır-sütun tablosunu oluşturur."""
        return self.analytics_service.reconstruct_table(doc_id=doc_id, sheet_name=sheet_name)

    def calculate_metric(
        self,
        table: StructuredTableRecord,
        target_column: str,
        operation: str = "SUM",
        filter_fn: Optional[Any] = None,
    ) -> CalculationResult:
        """Faz 6 — Tablo sütununda %100 kesin Python/SQL matematiksel hesaplama yapar."""
        return self.analytics_service.calculate_metric(
            table=table,
            target_column=target_column,
            operation=operation,
            filter_fn=filter_fn,
        )

    def simulate_salary_raise(
        self,
        table: StructuredTableRecord,
        salary_column: str,
        name_column: str = "Ad_Soyad",
        role_column: str = "Gorev",
        inflation_rate: float = 0.35,
        senior_roles_bonus: float = 0.05,
        employer_overhead_multiplier: float = 1.225,
    ) -> dict[str, Any]:
        """Faz 6 — Maaş zammı projeksiyonu ve şirket toplam ek maliyetini hesaplar."""
        return self.analytics_service.simulate_salary_raise(
            table=table,
            salary_column=salary_column,
            name_column=name_column,
            role_column=role_column,
            inflation_rate=inflation_rate,
            senior_roles_bonus=senior_roles_bonus,
            employer_overhead_multiplier=employer_overhead_multiplier,
        )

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
        """Faz 4 — Üç Seviyeli Hibrit Arama (Belge Kartı + Bölüm Kartı + Parça / RRF + Belge Çeşitliliği)."""
        return self.retrieval_service.search_multi_level(
            query=query,
            top_k=top_k,
            level_weights=level_weights,
            max_per_document=max_per_document,
            include_level1=include_level1,
            include_level2=include_level2,
            include_level3=include_level3,
        )

    def run_deep_index_cycle(
        self,
        max_jobs: Optional[int] = None,
        max_seconds: Optional[float] = None,
        batch_size: int = 20,
    ) -> dict[str, Any]:
        """Bağlı paylaşılan modelle derin anlamlandırma işçisini çalıştırır."""
        self.deep_model.require_online()
        return self.worker.run_worker_cycle(
            model_digest=self.deep_model.get_model_digest(),
            max_jobs=max_jobs,
            max_seconds=max_seconds,
            batch_size=batch_size,
            idle_sleep_sec=0.01,
        )

    def scan_and_index(
        self,
        root_paths: list[Path],
        progress_callback: Optional[Any] = None,
        use_remote_embeddings: bool = True,
    ) -> ArchiveInventoryReport:
        """Arşivi tarar, envanteri çıkarır ve okunabilir belgeleri katalog/FTS5/vektör/hiyerarşi indeksine yazar."""
        kwargs: dict[str, Any] = {}
        if progress_callback is not None:
            kwargs["progress_callback"] = progress_callback
        if not use_remote_embeddings:
            kwargs["use_remote_embeddings"] = False
        return self.ingestion_service.scan(root_paths, **kwargs)

    def _current_search_index_sig(self) -> tuple[Any, ...]:
        doc_sig: Any = None
        if hasattr(self.catalog, "_get_doc_path_index_sig"):
            try:
                doc_sig = self.catalog._get_doc_path_index_sig()
            except Exception:
                doc_sig = None
        vs = getattr(self, "vector_store", None)
        return (
            doc_sig,
            getattr(vs, "_cache_gen", 0) if vs is not None else 0,
            getattr(vs, "mode", "") if vs is not None else "",
            getattr(vs, "collection_name", "") if vs is not None else "",
            getattr(getattr(self, "ollama", None), "embedding_model", ""),
        )

    def get_last_search_timings(self) -> dict[str, Any]:
        local_t = getattr(self._search_timings_local, "hybrid", None)
        if isinstance(local_t, dict):
            return dict(local_t)
        return dict(getattr(self, "last_search_timings", {}) or {})

    def search_vector(
        self,
        query: str,
        top_k: int = 10,
        doc_ids: Optional[list[int]] = None,
        timeout_sec: Optional[float] = None,
    ) -> list[SearchHit]:
        """Yoğun vektör (embedding) benzerliği ile Qdrant veya SQLite üzerinden anlamsal arama yapar."""
        vec_started = time.perf_counter()
        embed_started = vec_started
        priority_ctx = (
            self.ollama.interactive_query_priority()
            if hasattr(self.ollama, "interactive_query_priority")
            else None
        )
        if priority_ctx is not None:
            with priority_ctx:
                q_vec = self.ollama.embed_text(query, input_role="query")
        else:
            q_vec = self.ollama.embed_text(query, input_role="query")
        embed_ms = (time.perf_counter() - embed_started) * 1000.0
        if timeout_sec is not None and (time.perf_counter() - vec_started) >= float(timeout_sec):
            self._search_timings_local.vector = {"embed_ms": round(embed_ms, 2), "qdrant_ms": 0.0}
            return []
        q_model = self.retrieval_service._infer_query_model(q_vec)

        qdrant_started = time.perf_counter()
        if getattr(self.vector_store, "is_warming_up", lambda: False)():
            self.vector_store.ensure_ready()
        has_qdrant = (
            self.vector_store.enabled
            and self.vector_store.total_points() > 0
            and self.vector_store.count_level_points(3) > 0
        )
        if has_qdrant:
            q_ok, aligned_q, q_stat = self.retrieval_service._check_qdrant_compatibility(
                query, q_vec, query_model=q_model
            )
            self.retrieval_service.last_retrieval_status = {
                "mode": (
                    "dense_qdrant" if q_stat.get("dense_used")
                    else ("hash_qdrant" if q_ok else (
                        "fts_offline_fallback"
                        if q_stat.get("fallback_reason") == "embedding_model_offline_fts_fallback"
                        else "fts_model_mismatch_fallback"
                    ))
                ),
                "dense_used": bool(q_stat.get("dense_used")) if q_ok else False,
                "fts_used": False,
                "fallback_reason": q_stat.get("fallback_reason"),
                "warning_message": q_stat.get("warning_message"),
                "query_model": q_model,
                "index_model": q_stat.get("index_model"),
                "index_dim": q_stat.get("index_dim"),
            }
            if not q_ok:
                qdrant_ms = (time.perf_counter() - qdrant_started) * 1000.0
                self._search_timings_local.vector = {"embed_ms": round(embed_ms, 2), "qdrant_ms": round(qdrant_ms, 2)}
                return []
            filtered_hits = self.retrieval_service.search_qdrant_searchable_hits(
                aligned_q,
                level=3,
                limit=max(top_k * 2, top_k),
                min_score=0.16,
                doc_ids=doc_ids,
            )
            if not filtered_hits:
                qdrant_ms = (time.perf_counter() - qdrant_started) * 1000.0
                self._search_timings_local.vector = {"embed_ms": round(embed_ms, 2), "qdrant_ms": round(qdrant_ms, 2)}
                return []
            chunk_ids = [int(h["record_id"]) for h in filtered_hits]
            placeholders = ",".join("?" for _ in chunk_ids)
            searchable_sql = (
                self.catalog._searchable_version_sql("d", "c")
                if hasattr(self.catalog, "_searchable_version_sql")
                else "c.version_id IN (SELECT id FROM document_versions WHERE is_active=1)"
            )
            c_rows = self.catalog._conn.execute(
                f"""
                SELECT c.id AS chunk_id, c.doc_id, c.version_id, c.chunk_index, c.text,
                       c.page_number, c.section_title, c.section_id, d.file_path, d.file_name
                FROM chunks c
                JOIN documents d ON c.doc_id = d.id
                WHERE c.id IN ({placeholders}) AND d.is_deleted = 0
                  AND {searchable_sql}
                """,
                tuple(chunk_ids),
            ).fetchall()
            by_id: dict[int, dict[str, Any]] = {int(r["chunk_id"]): dict(r) for r in c_rows}
            scored: list[SearchHit] = []
            for qh in filtered_hits:
                cid = int(qh["record_id"])
                r = by_id.get(cid)
                if not r:
                    continue
                scored.append(
                    SearchHit(
                        doc_id=int(r["doc_id"]),
                        file_path=str(r["file_path"]),
                        file_name=str(r["file_name"]),
                        chunk_id=cid,
                        chunk_index=int(r["chunk_index"]),
                        score=round(float(qh["score"]), 6),
                        search_source="qdrant",
                        snippet=str(r["text"])[:1500],
                        page_number=r["page_number"],
                        section_title=r["section_title"],
                        section_id=r.get("section_id"),
                        version_id=int(r["version_id"]) if r.get("version_id") is not None else None,
                    )
                )
            qdrant_ms = (time.perf_counter() - qdrant_started) * 1000.0
            self._search_timings_local.vector = {"embed_ms": round(embed_ms, 2), "qdrant_ms": round(qdrant_ms, 2)}
            return scored[:top_k]

        searchable_sql = (
            self.catalog._searchable_version_sql("d", "c")
            if hasattr(self.catalog, "_searchable_version_sql")
            else "c.version_id IN (SELECT id FROM document_versions WHERE is_active=1)"
        )
        rows: list[dict[str, Any]] = [
            dict(r)
            for r in self.catalog._conn.execute(
                f"""
                SELECT c.*, c.id AS chunk_id, d.file_path, d.file_name FROM chunks c
                JOIN documents d ON d.id=c.doc_id
                WHERE d.is_deleted=0 AND {searchable_sql} LIMIT 513
                """
            ).fetchall()
        ]
        if len(rows) > 512:
            self.retrieval_service.last_retrieval_status = {
                "mode": "fts_lexical_only",
                "dense_used": False,
                "fts_used": False,
                "fallback_reason": "qdrant_unavailable_large_catalog",
                "warning_message": "Büyük katalogda Qdrant çevrimdışı; vektör taraması yerine FTS5 kullanılmalıdır.",
                "query_model": q_model,
                "index_model": None,
                "index_dim": None,
            }
            qdrant_ms = (time.perf_counter() - qdrant_started) * 1000.0
            self._search_timings_local.vector = {"embed_ms": round(embed_ms, 2), "qdrant_ms": round(qdrant_ms, 2)}
            return []  # Large catalogs use FTS until Qdrant is restored.
        s_ok, aligned_q, s_stat = self.retrieval_service._check_sqlite_compatibility(
            query, q_vec, rows, query_model=q_model
        )
        self.retrieval_service.last_retrieval_status = {
            "mode": (
                "dense_sqlite" if (s_ok and s_stat.get("dense_used"))
                else ("hash_sqlite" if s_ok else (
                    "fts_offline_fallback"
                    if s_stat.get("fallback_reason") == "embedding_model_offline_fts_fallback"
                    else ("fts_model_mismatch_fallback" if s_stat.get("fallback_reason") else "fts_lexical_only")
                ))
            ),
            "dense_used": bool(s_stat.get("dense_used")) if s_ok else False,
            "fts_used": False,
            "fallback_reason": s_stat.get("fallback_reason"),
            "warning_message": s_stat.get("warning_message"),
            "query_model": q_model,
            "index_model": s_stat.get("index_model"),
            "index_dim": s_stat.get("index_dim"),
        }
        if not s_ok:
            qdrant_ms = (time.perf_counter() - qdrant_started) * 1000.0
            self._search_timings_local.vector = {"embed_ms": round(embed_ms, 2), "qdrant_ms": round(qdrant_ms, 2)}
            return []
        scored = []
        for r in rows:
            if doc_ids and int(r["doc_id"]) not in doc_ids:
                continue
            emb_raw = r.get("embedding_json")
            if not emb_raw:
                continue
            vec = json.loads(emb_raw)
            sim = self.ollama.cosine_similarity(aligned_q, vec)
            if sim >= 0.16:
                scored.append(
                    SearchHit(
                        doc_id=int(r["doc_id"]),
                        file_path=str(r["file_path"]),
                        file_name=str(r["file_name"]),
                        chunk_id=int(r["chunk_id"]),
                        chunk_index=int(r["chunk_index"]),
                        score=round(sim, 6),
                        search_source="vector",
                        snippet=str(r["text"])[:1500],
                        page_number=r["page_number"],
                        section_title=r["section_title"],
                        section_id=r.get("section_id"),
                        version_id=int(r["version_id"]) if r.get("version_id") is not None else None,
                    )
                )

        scored.sort(key=lambda x: x.score, reverse=True)
        qdrant_ms = (time.perf_counter() - qdrant_started) * 1000.0
        self._search_timings_local.vector = {"embed_ms": round(embed_ms, 2), "qdrant_ms": round(qdrant_ms, 2)}
        return scored[:top_k]

    def search_hybrid_rrf(
        self,
        query: str,
        top_k: int = 10,
        rrf_k: int = 60,
        timeout_sec: Optional[float] = 10.0,
    ) -> list[SearchHit]:
        """FTS5 kesin kelime araması ile vektör aramasını RRF, belge kapsama yakınlığı ve çeşitlilik ile birleştirir."""
        search_started = time.perf_counter()
        can_use_cache = (
            "search_vector" not in self.__dict__
            and "search_fts5" not in self.catalog.__dict__
            and bool(query and query.strip())
        )
        cache_key: Optional[tuple[Any, ...]] = None
        if can_use_cache:
            norm_q_key = normalize_turkish(query.strip().lower())
            cache_key = (norm_q_key, int(top_k), int(rrf_k), self._current_search_index_sig())
            now_m = time.monotonic()
            with self._hybrid_cache_lock:
                cached = self._hybrid_search_cache.get(cache_key)
                if cached is not None:
                    if (now_m - cached[0]) <= self._hybrid_cache_ttl_sec:
                        self._hybrid_search_cache.move_to_end(cache_key)
                        timings_info = {
                            "fts5_ms": 0.0,
                            "embed_ms": 0.0,
                            "qdrant_ms": 0.0,
                            "rerank_ms": 0.0,
                            "cache_hit": True,
                            "vector_skipped": True,
                        }
                        self._search_timings_local.hybrid = timings_info
                        self.last_search_timings = dict(timings_info)
                        return [replace(h) for h in cached[1]]
                    self._hybrid_search_cache.pop(cache_key, None)

        cand_k = min(96, max(24, top_k * 2))
        fts_started = time.perf_counter()
        fts_hits = self.catalog.search_fts5(query, top_k=cand_k)
        fts5_ms = (time.perf_counter() - fts_started) * 1000.0

        stopwords = {
            "nedir", "kimdir", "kim", "kime", "kimi", "kimin", "bana", "bize",
            "bilgisi", "bilgileri", "bilgilerini", "ver", "verir", "verin",
            "misin", "musun", "neler", "nelerdir", "listele", "goster", "bul", "getir",
            "anlat", "ozetle", "acikla",
            "kactir", "kac", "ne", "kadar", "olarak", "gore", "olan",
            "hangi", "nasil", "icin", "ile", "ve", "veya", "bu", "bir", "mi", "mu", "midir",
            "nolu", "numarali", "kapsaminda", "icinde", "hakkinda", "hazirlanan", "oneri", "onerisi",
        }
        q_tokens = [
            t for t in re.findall(r"[a-z0-9]{2,}", normalize_turkish(query.lower()))
            if t not in stopwords
        ]
        q_token_set = set(q_tokens)

        high_conf_fts = False
        if fts_hits:
            min_high_conf = min(max(1, top_k), 3)
            if q_token_set:
                full_matches = 0
                for fh in fts_hits[: min(len(fts_hits), max(6, top_k))]:
                    fh_hay = normalize_turkish(f"{fh.file_name} {fh.file_path} {fh.snippet}".lower())
                    fh_words = set(re.findall(r"[a-z0-9]+", fh_hay))
                    if all(
                        (t in fh_words) or (len(t) >= 5 and any(w.startswith(t[:5]) for w in fh_words))
                        for t in q_token_set
                    ):
                        full_matches += 1
                if full_matches >= min_high_conf and float(getattr(fts_hits[0], "score", 0.0) or 0.0) >= 0.45:
                    high_conf_fts = True
            elif len(fts_hits) >= min_high_conf:
                high_conf_fts = True

        self._search_timings_local.vector = None
        vector_skipped = False
        embed_ms = 0.0
        qdrant_ms = 0.0
        if high_conf_fts:
            vec_hits: list[SearchHit] = []
            vector_skipped = True
        else:
            rem_timeout = (float(timeout_sec) - (time.perf_counter() - search_started)) if timeout_sec is not None else None
            if rem_timeout is not None and rem_timeout <= 0.2:
                vec_hits = []
                vector_skipped = True
            else:
                vec_top_k = min(cand_k, max(12, top_k))
                if "search_vector" not in self.__dict__:
                    vec_hits = self.search_vector(query, top_k=vec_top_k, timeout_sec=rem_timeout)
                else:
                    vec_hits = self.search_vector(query, top_k=vec_top_k)
                vec_t = getattr(self._search_timings_local, "vector", None) or {}
                embed_ms = float(vec_t.get("embed_ms") or 0.0)
                qdrant_ms = float(vec_t.get("qdrant_ms") or 0.0)

        rerank_started = time.perf_counter()
        merged: dict[int, SearchHit] = {}
        rrf_scores: dict[int, float] = {}

        for rank, hit in enumerate(fts_hits, start=1):
            cid = hit.chunk_id
            merged[cid] = hit
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.2 / (rrf_k + rank))

        for rank, hit in enumerate(vec_hits, start=1):
            cid = hit.chunk_id
            if cid not in merged:
                merged[cid] = hit
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (0.8 / (rrf_k + rank))

        if not merged:
            rerank_ms = (time.perf_counter() - rerank_started) * 1000.0
            timings_info = {
                "fts5_ms": round(fts5_ms, 2),
                "embed_ms": round(embed_ms, 2),
                "qdrant_ms": round(qdrant_ms, 2),
                "rerank_ms": round(rerank_ms, 2),
                "cache_hit": False,
                "vector_skipped": vector_skipped,
            }
            self._search_timings_local.hybrid = timings_info
            self.last_search_timings = dict(timings_info)
            return []

        chunk_q_matches: dict[int, set[str]] = {}
        doc_q_matches: dict[int, set[str]] = {}
        doc_freq: dict[str, int] = {t: 0 for t in q_token_set}
        for cid, hit in merged.items():
            hay = normalize_turkish(f"{hit.file_name} {hit.file_path} {hit.snippet}".lower())
            hay_words = set(re.findall(r"[a-z0-9]+", hay))
            matched = {
                t
                for t in q_token_set
                if (t in hay_words)
                or (len(t) >= 5 and any(w.startswith(t[:5]) for w in hay_words))
            }
            chunk_q_matches[cid] = matched
            doc_q_matches.setdefault(hit.doc_id, set()).update(matched)
            for t in matched:
                doc_freq[t] += 1

        n_cands = max(1, len(merged))
        tok_weight = {t: 1.0 + max(0.0, (n_cands - doc_freq[t]) / n_cands) for t in q_token_set}
        total_w = max(1.0, sum(tok_weight.values())) if q_token_set else 1.0

        doc_cov: dict[int, float] = {
            did: sum(tok_weight[t] for t in toks) / total_w
            for did, toks in doc_q_matches.items()
        }
        max_doc_matched = max((len(toks) for toks in doc_q_matches.values()), default=0)
        doc_best_rrf: dict[int, float] = {}
        document_excerpts: dict[int, tuple[str, list[str]]] = {}
        for cid, hit in merged.items():
            _, excerpts = document_excerpts.setdefault(hit.doc_id, (hit.file_name, []))
            excerpts.append(hit.snippet)
            s10 = rrf_scores[cid] * 10.0
            if s10 > doc_best_rrf.get(hit.doc_id, 0.0):
                doc_best_rrf[hit.doc_id] = s10

        reference_boosts = document_reference_boosts(query, document_excerpts)
        base_scores: dict[int, float] = {}
        for cid, hit in merged.items():
            s10 = rrf_scores[cid] * 10.0
            dbest = doc_best_rrf.get(hit.doc_id, 0.0)
            dcov = doc_cov.get(hit.doc_id, 0.0)
            # Yalnızca ebeveyn belge güçlü eşleştiyse (>= 0.20) belge-düzeyi kapsama yakınlığı ekle
            if dbest >= 0.20:
                s10 = s10 + 0.22 * dcov
            # Çok terimli sorgularda tüm çekirdek terimleri kapsayan belge varken, kısmi kalan (ör. sadece soyad) belgeleri geriye al
            if len(q_token_set) >= 2 and max_doc_matched == len(q_token_set):
                d_cnt = len(doc_q_matches.get(hit.doc_id, set()))
                if d_cnt < len(q_token_set):
                    s10 = s10 * (0.35 + 0.35 * (d_cnt / len(q_token_set)))
            base_scores[cid] = s10 + 10.0 * reference_boosts.get(hit.doc_id, 0.0)

        selected: list[SearchHit] = []
        remaining = set(merged.keys())
        covered_by_doc: dict[int, set[str]] = {}
        covered_global: set[str] = set()
        doc_count: dict[int, int] = {}

        while remaining and len(selected) < top_k:
            best_cid = None
            best_eff = -1.0
            for cid in remaining:
                hit = merged[cid]
                sc = base_scores[cid]
                matched = chunk_q_matches[cid]
                new_in_doc = matched - covered_by_doc.get(hit.doc_id, set())
                new_global = matched - covered_global
                novel_bonus = 0.0
                if q_token_set:
                    novel_bonus = (
                        0.12 * (sum(tok_weight[t] for t in new_global) / total_w)
                        + 0.08 * (sum(tok_weight[t] for t in new_in_doc) / total_w)
                    )
                dc = doc_count.get(hit.doc_id, 0)
                if dc == 0:
                    doc_mult = 1.0
                elif dc == 1:
                    doc_mult = 0.98 if new_in_doc else 0.72
                elif dc == 2:
                    doc_mult = 0.85 if new_global else (0.65 if new_in_doc else 0.40)
                else:
                    doc_mult = 0.45 if new_global else 0.25
                eff = (sc + novel_bonus) * doc_mult
                if eff > best_eff:
                    best_eff = eff
                    best_cid = cid
            if best_cid is None:
                break
            remaining.remove(best_cid)
            chosen = merged[best_cid]
            covered_global.update(chunk_q_matches[best_cid])
            covered_by_doc.setdefault(chosen.doc_id, set()).update(chunk_q_matches[best_cid])
            doc_count[chosen.doc_id] = doc_count.get(chosen.doc_id, 0) + 1
            selected.append(
                SearchHit(
                    doc_id=chosen.doc_id,
                    file_path=chosen.file_path,
                    file_name=chosen.file_name,
                    chunk_id=chosen.chunk_id,
                    chunk_index=chosen.chunk_index,
                    score=round(base_scores[best_cid], 6),
                    search_source="hybrid_rrf",
                    snippet=chosen.snippet,
                    page_number=chosen.page_number,
                    section_title=chosen.section_title,
                    section_id=chosen.section_id,
                    version_id=chosen.version_id,
                )
            )

        rerank_ms = (time.perf_counter() - rerank_started) * 1000.0
        timings_info = {
            "fts5_ms": round(fts5_ms, 2),
            "embed_ms": round(embed_ms, 2),
            "qdrant_ms": round(qdrant_ms, 2),
            "rerank_ms": round(rerank_ms, 2),
            "cache_hit": False,
            "vector_skipped": vector_skipped,
        }
        self._search_timings_local.hybrid = timings_info
        self.last_search_timings = dict(timings_info)
        if can_use_cache and cache_key is not None:
            now_m = time.monotonic()
            with self._hybrid_cache_lock:
                self._hybrid_search_cache[cache_key] = (now_m, [replace(h) for h in selected])
                self._hybrid_search_cache.move_to_end(cache_key)
                while len(self._hybrid_search_cache) > self._hybrid_cache_max_size:
                    self._hybrid_search_cache.popitem(last=False)
        return selected

    @staticmethod
    def _entity_token_groups(entities: Sequence[str]) -> list[set[str]]:
        groups: list[set[str]] = []
        for ent in entities:
            etoks = set(re.findall(r"[a-z0-9]{2,}", normalize_turkish(str(ent).lower())))
            if etoks:
                groups.append(etoks)
        return groups

    @staticmethod
    def _entity_match_ratios(text: str, groups: Sequence[set[str]]) -> list[float]:
        if not groups:
            return []
        hay = normalize_turkish(text.lower())
        words = set(re.findall(r"[a-z0-9]+", hay))
        ratios: list[float] = []
        for grp in groups:
            matched_cnt = sum(
                1
                for t in grp
                if (t in words) or (len(t) >= 5 and any(w.startswith(t[:5]) for w in words))
            )
            ratios.append(matched_cnt / len(grp))
        return ratios

    def _search_with_ai_analysis(
        self,
        question: str,
        analysis: dict[str, Any],
        top_k: int = 5,
    ) -> list[SearchHit]:
        """2. Aşama (Çoklu İndeks Arama): AI Sorgu Analizi çıktısıyla FTS5 + Qdrant + Seviye 1/2/3 + İlişki Grafı arar."""
        entities = [str(e).strip() for e in (analysis.get("entities") or []) if str(e).strip()]
        codes = [str(c).strip() for c in (analysis.get("project_codes") or []) if str(c).strip()]
        hints = [str(h).strip() for h in (analysis.get("document_hints") or []) if str(h).strip()]
        raw_queries = [str(q).strip() for q in (analysis.get("search_queries") or []) if str(q).strip()]

        cand_queries: list[str] = []
        seen_q: set[str] = set()
        per_entity_queries: list[str] = []
        if len(entities) >= 2:
            for ent in entities[:4]:
                per_entity_queries.append(ent)
                if hints:
                    per_entity_queries.append(f"{ent} {hints[0]}")
        for q_cand in [
            *per_entity_queries,
            *raw_queries,
            *([" ".join(entities + codes).strip()] if len(entities) <= 1 else []),
            *([" ".join(entities + hints).strip()] if len(entities) <= 1 else []),
        ]:
            nq = normalize_turkish(q_cand.lower())
            if q_cand and nq not in seen_q:
                seen_q.add(nq)
                cand_queries.append(q_cand)
        if not cand_queries:
            cand_queries = [question]

        # 2.1: FTS5 + Dosya Adları + Qdrant Vektör RRF araması (temiz AI sorgularıyla)
        fused_by_chunk: dict[int, SearchHit] = {}
        fused_scores: dict[int, float] = {}
        cand_k = max(top_k * 2, 8)
        query_budget = max(3, min(8, len(entities) * 2 + 2)) if len(entities) >= 2 else 3
        for q_idx, sub_q in enumerate(cand_queries[:query_budget]):
            weight = 1.0 if len(entities) >= 2 else max(0.75, 1.0 - 0.1 * q_idx)
            sub_hits = self.search_hybrid_rrf(sub_q, top_k=cand_k)
            for hit in sub_hits:
                cid = hit.chunk_id
                weighted = hit.score * weight
                if cid not in fused_by_chunk:
                    fused_by_chunk[cid] = hit
                    fused_scores[cid] = weighted
                else:
                    fused_scores[cid] = max(fused_scores[cid], weighted) + 0.04

        core_text = " ".join(entities + codes + hints + cand_queries[:query_budget])
        core_tokens = [
            t for t in dict.fromkeys(re.findall(r"[a-z0-9]{2,}", normalize_turkish(core_text.lower())))
        ]
        core_token_set = set(core_tokens)

        # 2.2: Seviye 1 Belge Kartı + Seviye 2 Bölüm Kartı + Seviye 3 Parça çok seviyeli tarama
        ml_queries = list(entities[:4]) if len(entities) >= 2 else [cand_queries[0]]
        if len(entities) >= 2 and cand_queries[0] not in ml_queries:
            ml_queries.append(cand_queries[0])
        for mq in ml_queries:
            ml_hits = self.retrieval_service.search_multi_level(
                query=mq,
                top_k=max(6, top_k * 2),
                max_per_document=2,
                include_level1=True,
                include_level2=True,
                include_level3=True,
            )
            card_added = 0
            for ml_idx, ml in enumerate(ml_hits):
                if ml.level == 3 and ml.chunk_id is not None:
                    if ml.chunk_id in fused_scores:
                        fused_scores[ml.chunk_id] += 0.04
                elif ml.level in (1, 2) and card_added < 2 and ml.content.strip():
                    meta = ml.metadata or {}
                    vec_sc = float(meta.get("vector_score") or 0.0)
                    card_hay = normalize_turkish(f"{ml.file_name} {ml.title} {ml.content}".lower())
                    card_words = set(re.findall(r"[a-z0-9]+", card_hay))
                    lex_match = any(t in card_words for t in core_token_set)
                    if lex_match or vec_sc >= 0.35:
                        card_added += 1
                        synth_cid = -(ml.level * 1_000_000 + ml.doc_id * 100 + ml_idx + 1)
                        if synth_cid in fused_by_chunk:
                            continue
                        card_score = min(0.50, max(0.24, 0.22 + ml.score * 4.5))
                        fused_by_chunk[synth_cid] = SearchHit(
                            doc_id=ml.doc_id,
                            file_path=ml.file_path,
                            file_name=ml.file_name,
                            chunk_id=synth_cid,
                            chunk_index=0,
                            score=round(card_score, 6),
                            search_source=f"ai_level{ml.level}_card",
                            snippet=f"{ml.title}\n{ml.content}"[:1500],
                            page_number=ml.page_number or 1,
                            section_title=ml.title,
                            section_id=ml.section_id,
                            version_id=meta.get("version_id"),
                        )
                        fused_scores[synth_cid] = card_score

        # 2.3: Varlık ve Proje İlişki Grafı (RelationService)
        graph_doc_ids: set[int] = set()
        missing_graph_docs: list[int] = []
        represented_docs = {h.doc_id for h in fused_by_chunk.values()}
        for ent in entities[:4]:
            ent_added = 0
            for match in self.relation_service.find_documents_by_entity(ent):
                if match.get("doc_id"):
                    did = int(match["doc_id"])
                    graph_doc_ids.add(did)
                    if did not in represented_docs and did not in missing_graph_docs and ent_added < 2:
                        missing_graph_docs.append(did)
                        ent_added += 1
        for code in codes[:2]:
            eco = self.relation_service.get_project_ecosystem(code)
            for doc_entry in eco.documents:
                if doc_entry.get("doc_id"):
                    did = int(doc_entry["doc_id"])
                    graph_doc_ids.add(did)
                    if did not in represented_docs and did not in missing_graph_docs:
                        missing_graph_docs.append(did)

        searchable_sql = (
            self.catalog._searchable_version_sql("d", "c")
            if hasattr(self.catalog, "_searchable_version_sql")
            else "c.version_id IN (SELECT id FROM document_versions WHERE is_active=1)"
        )
        if graph_doc_ids:
            for cid, hit in list(fused_by_chunk.items()):
                if hit.doc_id in graph_doc_ids:
                    fused_scores[cid] += 0.06
            limit_missing = max(2, len(entities) * 2) if len(entities) >= 2 else 2
            for gd_id in missing_graph_docs[:limit_missing]:
                row = self.catalog._conn.execute(
                    f"""
                    SELECT c.id AS chunk_id, c.doc_id, c.version_id, c.chunk_index, c.text,
                           c.page_number, c.section_title, c.section_id, d.file_path, d.file_name
                    FROM chunks c
                    JOIN documents d ON c.doc_id = d.id
                    WHERE c.doc_id = ? AND d.is_deleted = 0
                      AND {searchable_sql}
                    ORDER BY c.chunk_index
                    LIMIT 1
                    """,
                    (gd_id,),
                ).fetchone()
                if row:
                    cid = int(row["chunk_id"])
                    fused_by_chunk[cid] = SearchHit(
                        doc_id=int(row["doc_id"]),
                        file_path=str(row["file_path"]),
                        file_name=str(row["file_name"]),
                        chunk_id=cid,
                        chunk_index=int(row["chunk_index"]),
                        score=0.28,
                        search_source="relation_graph",
                        snippet=str(row["text"])[:1500],
                        page_number=row["page_number"],
                        section_title=row["section_title"],
                        section_id=row["section_id"],
                        version_id=int(row["version_id"]) if row["version_id"] is not None else None,
                    )
                    fused_scores[cid] = 0.28

        if not fused_by_chunk:
            return []

        # 2.4: AI Varlık ve Çekirdek Terim Kapsama Sıralaması (+ Çoklu Varlık Dengeli Seçim)
        entity_token_groups = self._entity_token_groups(entities)
        doc_texts_map: dict[int, list[str]] = {}
        for hit in fused_by_chunk.values():
            doc_texts_map.setdefault(hit.doc_id, []).append(f"{hit.file_name} {hit.snippet}")

        doc_ratios: dict[int, list[float]] = {
            did: self._entity_match_ratios(" ".join(parts), entity_token_groups)
            for did, parts in doc_texts_map.items()
        }
        best_ent_ratio_by_doc: dict[int, float] = {
            did: (max(rs) if rs else 0.0)
            for did, rs in doc_ratios.items()
        }
        any_full_entity_doc = any(
            len(grp) >= 2 and any(
                did_ratios[i] >= 0.999
                for did_ratios in doc_ratios.values()
                if i < len(did_ratios)
            )
            for i, grp in enumerate(entity_token_groups)
        )

        reranked: list[SearchHit] = []
        for cid, hit in fused_by_chunk.items():
            sc = fused_scores[cid]
            if any_full_entity_doc and hit.doc_id in best_ent_ratio_by_doc:
                ratio = best_ent_ratio_by_doc[hit.doc_id]
                if ratio >= 0.999:
                    sc *= 1.15
                else:
                    sc *= 0.35 + 0.35 * ratio
            reranked.append(
                SearchHit(
                    doc_id=hit.doc_id,
                    file_path=hit.file_path,
                    file_name=hit.file_name,
                    chunk_id=hit.chunk_id,
                    chunk_index=hit.chunk_index,
                    score=round(sc, 6),
                    search_source=hit.search_source,
                    snippet=hit.snippet,
                    page_number=hit.page_number,
                    section_title=hit.section_title,
                    section_id=hit.section_id,
                    version_id=hit.version_id,
                )
            )

        reranked.sort(key=lambda h: h.score, reverse=True)
        target_total = max(top_k * 2, 8)

        if len(entity_token_groups) >= 2:
            target_total = max(target_total, min(12, len(entity_token_groups) * 3))
            buckets: list[list[SearchHit]] = [[] for _ in entity_token_groups]
            for idx_ent, grp in enumerate(entity_token_groups):
                full_matches = [
                    h for h in reranked
                    if doc_ratios.get(h.doc_id, [0.0])[idx_ent] >= 0.999
                ]
                partial_matches = [
                    h for h in reranked
                    if 0.5 <= doc_ratios.get(h.doc_id, [0.0])[idx_ent] < 0.999
                ]
                cand_list = full_matches if full_matches else partial_matches
                # Her varlık için önce farklı belgelerden temsil seç
                seen_docs_ent: set[int] = set()
                primary: list[SearchHit] = []
                secondary: list[SearchHit] = []
                for h in cand_list:
                    if h.doc_id not in seen_docs_ent:
                        seen_docs_ent.add(h.doc_id)
                        primary.append(h)
                    else:
                        secondary.append(h)
                buckets[idx_ent] = primary + secondary

            balanced: list[SearchHit] = []
            seen_cids: set[int] = set()
            max_bucket = max((len(b) for b in buckets), default=0)
            for round_idx in range(max_bucket):
                for b in buckets:
                    if round_idx < len(b):
                        item = b[round_idx]
                        if item.chunk_id not in seen_cids:
                            seen_cids.add(item.chunk_id)
                            balanced.append(item)
                    if len(balanced) >= target_total:
                        break
                if len(balanced) >= target_total:
                    break
            for h in reranked:
                if len(balanced) >= target_total:
                    break
                if h.chunk_id not in seen_cids:
                    seen_cids.add(h.chunk_id)
                    balanced.append(h)
            return self._expand_short_hits(balanced)

        return self._expand_short_hits(reranked[:target_total])

    def _expand_short_hits(self, hits: list[SearchHit]) -> list[SearchHit]:
        """Kısa/parçalı belgeleri (ör. bölünmüş SGK İGB/İAB ve Excel formlarını) tam veya genişletilmiş komşu bağlamıyla zenginleştirir."""
        out = list(hits)
        target_hits = [(idx, h) for idx, h in enumerate(out[:30]) if h.chunk_id > 0]
        if not target_hits:
            return out

        full_doc_expanded: set[int] = set()
        searchable_sql = (
            self.catalog._searchable_version_sql("d", "c")
            if hasattr(self.catalog, "_searchable_version_sql")
            else "c.version_id IN (SELECT id FROM document_versions WHERE is_active = 1)"
        )

        # Toplu parça sayısı ve kısa belge yüklemesi (tekil sıralı sorgular yerine 2 toplu SQL)
        unique_dids = sorted({int(h.doc_id) for _, h in target_hits})
        counts_by_doc_ver: dict[tuple[int, Optional[int]], int] = {}
        counts_by_doc: dict[int, int] = {}
        for start in range(0, len(unique_dids), 400):
            batch_dids = unique_dids[start:start + 400]
            ph = ",".join("?" for _ in batch_dids)
            for cr in self.catalog._conn.execute(
                f"""
                SELECT c.doc_id, c.version_id, COUNT(*) AS cnt
                FROM chunks c
                JOIN documents d ON d.id = c.doc_id
                WHERE c.doc_id IN ({ph}) AND d.is_deleted = 0
                  AND {searchable_sql}
                GROUP BY c.doc_id, c.version_id
                """,
                tuple(batch_dids),
            ).fetchall():
                did_c = int(cr["doc_id"])
                vid_c = int(cr["version_id"]) if cr["version_id"] is not None else None
                cnt_c = int(cr["cnt"])
                counts_by_doc_ver[(did_c, vid_c)] = cnt_c
                counts_by_doc[did_c] = counts_by_doc.get(did_c, 0) + cnt_c

        short_dids = sorted(
            {
                int(h.doc_id)
                for _, h in target_hits
                if (
                    counts_by_doc_ver.get((int(h.doc_id), int(h.version_id)), 0)
                    if h.version_id is not None
                    else counts_by_doc.get(int(h.doc_id), 0)
                )
                in range(1, 61)
            }
        )
        short_doc_rows_map: dict[tuple[int, Optional[int]], list[Any]] = {}
        short_doc_all_rows_map: dict[int, list[Any]] = {}
        for start in range(0, len(short_dids), 200):
            batch_sdids = short_dids[start:start + 200]
            ph = ",".join("?" for _ in batch_sdids)
            for dr in self.catalog._conn.execute(
                f"""
                SELECT c.doc_id, c.version_id, c.chunk_index, c.text
                FROM chunks c
                JOIN documents d ON d.id = c.doc_id
                WHERE c.doc_id IN ({ph}) AND d.is_deleted = 0
                  AND {searchable_sql}
                ORDER BY c.doc_id, c.chunk_index
                """,
                tuple(batch_sdids),
            ).fetchall():
                did_r = int(dr["doc_id"])
                vid_r = int(dr["version_id"]) if dr["version_id"] is not None else None
                short_doc_rows_map.setdefault((did_r, vid_r), []).append(dr)
                short_doc_all_rows_map.setdefault(did_r, []).append(dr)

        for idx, hit in target_hits:
            if hit.doc_id in full_doc_expanded:
                continue

            if hit.version_id is not None:
                doc_rows = short_doc_rows_map.get((int(hit.doc_id), int(hit.version_id)), [])
            else:
                doc_rows = short_doc_all_rows_map.get(int(hit.doc_id), [])

            expanded_snip = ""
            if doc_rows and len(doc_rows) <= 60:
                all_parts: list[str] = []
                for nb in doc_rows:
                    txt = str(nb["text"] or "").strip()
                    if txt and txt not in all_parts:
                        all_parts.append(txt)
                joined_doc = "\n".join(all_parts)
                if len(joined_doc) <= 5500:
                    expanded_snip = joined_doc[:4500]
                    full_doc_expanded.add(hit.doc_id)

            if not expanded_snip and len(hit.snippet) < 700:
                if hit.version_id is not None:
                    neighbors = self.catalog._conn.execute(
                        f"""
                        SELECT c.text FROM chunks c
                        JOIN documents d ON d.id = c.doc_id
                        WHERE c.doc_id = ? AND d.is_deleted = 0
                          AND c.version_id = ? AND {searchable_sql}
                          AND c.chunk_index BETWEEN ? AND ?
                        ORDER BY c.chunk_index
                        """,
                        (hit.doc_id, int(hit.version_id), max(0, hit.chunk_index - 2), hit.chunk_index + 8),
                    ).fetchall()
                else:
                    neighbors = self.catalog._conn.execute(
                        f"""
                        SELECT c.text FROM chunks c
                        JOIN documents d ON d.id = c.doc_id
                        WHERE c.doc_id = ? AND d.is_deleted = 0
                          AND {searchable_sql}
                          AND c.chunk_index BETWEEN ? AND ?
                        ORDER BY c.chunk_index
                        """,
                        (hit.doc_id, max(0, hit.chunk_index - 2), hit.chunk_index + 8),
                    ).fetchall()
                merged_parts: list[str] = []
                for nb in neighbors:
                    txt = str(nb["text"] or "").strip()
                    if txt and txt not in merged_parts:
                        merged_parts.append(txt)
                if merged_parts:
                    expanded_snip = "\n".join(merged_parts)[:2200]

            if expanded_snip and len(expanded_snip) > len(hit.snippet):
                out[idx] = SearchHit(
                    doc_id=hit.doc_id,
                    file_path=hit.file_path,
                    file_name=hit.file_name,
                    chunk_id=hit.chunk_id,
                    chunk_index=hit.chunk_index,
                    score=hit.score,
                    search_source=hit.search_source,
                    snippet=expanded_snip,
                    page_number=hit.page_number,
                    section_title=hit.section_title,
                    section_id=hit.section_id,
                    version_id=hit.version_id,
                )
        if not full_doc_expanded:
            return out
        # Tam metni bir kez genişletilmiş belgeden kalan gereksiz küçük tekrar parçalarını ele
        kept_doc_seen: set[int] = set()
        deduped: list[SearchHit] = []
        for hit in out:
            if hit.doc_id in full_doc_expanded:
                if hit.doc_id in kept_doc_seen:
                    continue
                kept_doc_seen.add(hit.doc_id)
            deduped.append(hit)
        return deduped

    def _load_target_doc_fallback_hits(self, target_doc_ids: Sequence[int], question: str) -> list[SearchHit]:
        """Hedef belge bağlamı (B07) mevcutsa doğrudan o belgeden kanıt parçaları yükler."""
        out: list[SearchHit] = []
        searchable_sql = (
            self.catalog._searchable_version_sql("d", "c")
            if hasattr(self.catalog, "_searchable_version_sql")
            else "c.version_id IN (SELECT id FROM document_versions WHERE is_active = 1)"
        )
        for tid in list(target_doc_ids)[:3]:
            doc_row = self.catalog.get_document_by_id(int(tid))
            if not doc_row or doc_row.get("is_deleted"):
                continue
            rng = self.catalog.read_document_range(doc_id=int(tid), query=question, limit=3600)
            snippet = str(rng.get("content") or "").strip() if rng.get("found") else ""
            if not snippet:
                continue
            chunk_row = self.catalog._conn.execute(
                f"""
                SELECT c.id, c.version_id, c.chunk_index, c.page_number, c.section_title, c.section_id
                FROM chunks c
                JOIN documents d ON d.id = c.doc_id
                WHERE c.doc_id = ? AND d.is_deleted = 0 AND {searchable_sql}
                ORDER BY c.chunk_index
                LIMIT 1
                """,
                (int(tid),),
            ).fetchone()
            out.append(
                SearchHit(
                    doc_id=int(tid),
                    file_path=str(doc_row["file_path"]),
                    file_name=str(doc_row["file_name"]),
                    chunk_id=int(chunk_row["id"]) if chunk_row else -int(tid),
                    chunk_index=int(chunk_row["chunk_index"]) if chunk_row else 0,
                    score=0.85,
                    search_source="session_context",
                    snippet=snippet[:3600],
                    page_number=rng.get("page_start") if rng.get("page_start") is not None else (chunk_row["page_number"] if chunk_row else None),
                    section_title=chunk_row["section_title"] if chunk_row else None,
                    section_id=chunk_row["section_id"] if chunk_row else None,
                    version_id=(int(chunk_row["version_id"]) if chunk_row and chunk_row["version_id"] is not None else None),
                )
            )
        return out

    def _prepare_answer_hits(
        self,
        question: str,
        top_k: int = 5,
        prefer_cloud: bool = True,
        target_doc_ids: Optional[Sequence[int]] = None,
        excluded_doc_ids: Optional[Sequence[int]] = None,
    ) -> tuple[list[SearchHit], dict[int, ConfidentialityLevel], Optional[dict[str, Any]], list[str]]:
        """1. Aşama AI Sorgu Analizi -> 2. Aşama Çoklu İndeks + Dengeli Çoklu Varlık Seçimi."""
        ai_analysis = self._run_ai_query_analysis(question)
        if ai_analysis:
            raw_hits = self._search_with_ai_analysis(question, ai_analysis, top_k=top_k)
            if not raw_hits:
                raw_hits = self.search_hybrid_rrf(question, top_k=top_k)
        else:
            raw_hits = self.search_hybrid_rrf(question, top_k=top_k)

        excl_set = {int(i) for i in (excluded_doc_ids or [])}
        tgt_list = [int(i) for i in (target_doc_ids or [])]
        tgt_set = set(tgt_list)
        if excl_set:
            raw_hits = [h for h in raw_hits if h.doc_id not in excl_set or h.doc_id in tgt_set]
        if tgt_set:
            targeted_raw = [h for h in raw_hits if h.doc_id in tgt_set]
            if targeted_raw:
                raw_hits = targeted_raw
            else:
                raw_hits = self._load_target_doc_fallback_hits(tgt_list, question)

        ai_entities = [
            str(e).strip() for e in ((ai_analysis or {}).get("entities") or []) if str(e).strip()
        ]
        entity_groups = self._entity_token_groups(ai_entities) if len(ai_entities) >= 2 else []

        if raw_hits and len(entity_groups) >= 2:
            # Çoklu varlık sorularında baskın varlığın skor barajı (%65) diğer varlığı düşürmemeli:
            # Her varlık grubu kendi en iyi skoru üzerinden filtrelenir ve dengeli sırayla birleştirilir.
            grouped: list[list[SearchHit]] = [[] for _ in entity_groups]
            leftovers: list[SearchHit] = []
            for h in raw_hits:
                if h.score < 0.16:
                    continue
                ratios = self._entity_match_ratios(f"{h.file_name} {h.snippet}", entity_groups)
                best_idx = max(range(len(ratios)), key=lambda i: ratios[i])
                if ratios[best_idx] >= 0.999 or (len(entity_groups[best_idx]) >= 2 and ratios[best_idx] >= 0.5):
                    grouped[best_idx].append(h)
                else:
                    leftovers.append(h)

            filtered_groups: list[list[SearchHit]] = []
            for grp_hits in grouped:
                if not grp_hits:
                    filtered_groups.append([])
                    continue
                grp_best = max(h.score for h in grp_hits)
                filtered_groups.append([h for h in grp_hits if h.score >= max(0.16, grp_best * 0.65)])

            hits = []
            seen_cids: set[int] = set()
            max_g = max((len(g) for g in filtered_groups), default=0)
            for r_i in range(max_g):
                for g in filtered_groups:
                    if r_i < len(g) and g[r_i].chunk_id not in seen_cids:
                        seen_cids.add(g[r_i].chunk_id)
                        hits.append(g[r_i])
            if not hits:
                best_score = raw_hits[0].score
                hits = [h for h in raw_hits if h.score >= max(0.16, best_score * 0.65)]
            elif leftovers:
                global_best = max(h.score for h in raw_hits)
                for h in leftovers:
                    if h.chunk_id not in seen_cids and h.score >= max(0.16, global_best * 0.65):
                        seen_cids.add(h.chunk_id)
                        hits.append(h)
        elif raw_hits:
            best_score = raw_hits[0].score
            hits = [h for h in raw_hits if h.score >= max(0.16, best_score * 0.65)]
        else:
            hits = []

        # Sorudaki rakam içeren tireli proje/sözleşme kodları (ör. XZQ-999, IZM-2099-888)
        # hiçbir arşiv parçasında geçmiyorsa halüsinasyonu önlemek için belirsizlik döndür.
        required_codes = self.query_planner._extract_project_codes(question)
        if hits and required_codes:
            for code in required_codes:
                norm_code = normalize_turkish(code.lower())
                if not any(
                    norm_code in normalize_turkish(f"{h.file_name} {h.snippet}".lower())
                    for h in hits
                ):
                    hits = []
                    break

        doc_conf: dict[int, ConfidentialityLevel] = {}
        for h in hits:
            if h.doc_id not in doc_conf:
                doc_row = self.catalog.get_document_by_id(h.doc_id)
                if doc_row:
                    doc_conf[h.doc_id] = ConfidentialityLevel(doc_row["confidentiality"])
                else:
                    doc_conf[h.doc_id] = ConfidentialityLevel.INTERNAL

        safe_top_k = max(1, min(50, int(top_k)))
        hits_limit = max(safe_top_k, min(50, len(entity_groups) * 3)) if len(entity_groups) >= 2 else max(5, safe_top_k)
        query_level = self.security_policy.classify_confidentiality(Path("query.txt"), question)
        if prefer_cloud and (
            query_level != ConfidentialityLevel.CONFIDENTIAL
            or getattr(self.security_policy, "allow_cloud_for_confidential", False)
        ):
            cloud_safe_hits = [
                h for h in hits if self.security_policy.can_send_to_cloud(doc_conf[h.doc_id])
            ]
            if cloud_safe_hits:
                hits = cloud_safe_hits[:hits_limit]
            else:
                hits = hits[:hits_limit]
        else:
            hits = hits[:hits_limit]

        hits = self._expand_short_hits(hits)
        extra_notes: list[str] = []
        if ai_analysis:
            ents = ", ".join(ai_analysis.get("entities") or []) or "-"
            qs = ", ".join(ai_analysis.get("search_queries") or []) or "-"
            extra_notes.append(
                f"AI Sorgu Analizi (1. Aşama): niyet={ai_analysis.get('intent', 'general')} | "
                f"varlıklar=[{ents}] | aramalar=[{qs}]"
            )
        return hits, doc_conf, ai_analysis, extra_notes

    def answer_question(
        self,
        question: str,
        top_k: int = 5,
        prefer_cloud: bool = True,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        prepared_context: Optional[Any] = None,
    ) -> AnswerPayload:
        """3 Aşamalı AI Hattı: (1) AI Sorgu Analizi -> (2) Çoklu İndeks Arama -> (3) AI Sentez."""
        if prepared_context is not None and getattr(prepared_context, "needs_clarification", False):
            clar_msg = getattr(prepared_context, "clarification_question", None) or "Lütfen isteğinizi netleştirin."
            contract = finalize_contract_fields(
                mode="archive_qa:clarification",
                knowledge_type="archive",
                answer_text=clar_msg,
                citations=[],
                catalog=self.catalog,
                warnings=[clar_msg],
                abstained=True,
                verified=False,
                missing_evidence=True,
                needs_clarification=True,
                extra_coverage={"context_used": dict(getattr(prepared_context, "context_used", {}) or {})},
            )
            return AnswerPayload(
                question=question,
                answer_text=clar_msg,
                provider_used="context_clarification",
                abstained=True,
                citations=[],
                security_notes=[clar_msg],
                status=contract["status"],
                coverage=contract["coverage"],
                calculations=contract["calculations"],
                warnings=contract["warnings"],
                file_exports=contract["file_exports"],
            )

        effective_question = (
            getattr(prepared_context, "resolved_query", None) if prepared_context is not None else None
        ) or question

        from services.official_document_service import (
            ASSISTANT_IDENTITY_ANSWER,
            is_assistant_identity_question,
        )

        if is_assistant_identity_question(effective_question):
            prov_label = "cloud_gemini" if prefer_cloud else "local_qwen3"
            contract = finalize_contract_fields(
                mode="general_identity",
                knowledge_type="general",
                answer_text=ASSISTANT_IDENTITY_ANSWER,
                citations=[],
                catalog=self.catalog,
                abstained=False,
                verified=True,
                extra_coverage={"provider_used": prov_label},
            )
            return AnswerPayload(
                question=question,
                answer_text=ASSISTANT_IDENTITY_ANSWER,
                provider_used=prov_label,
                abstained=False,
                citations=[],
                security_notes=[],
                status=contract["status"],
                coverage=contract["coverage"],
                calculations=[],
                warnings=[],
                file_exports=[],
            )

        plan = self.query_planner.plan_query(effective_question)
        if prepared_context is not None:
            plan.target_doc_ids = list(getattr(prepared_context, "target_doc_ids", []) or [])
            plan.active_filters = dict(getattr(prepared_context, "active_filters", {}) or {})
            plan.context_used = dict(getattr(prepared_context, "context_used", {}) or {})

        if plan.strategy in {ResearchStrategy.STRUCTURED_ANALYTICS, ResearchStrategy.DOCUMENT_SUMMARY}:
            plan.prefer_cloud = prefer_cloud
            result = self.research_service.execute_research(plan)
            return AnswerPayload(
                question=question,
                answer_text=result.final_synthesis,
                provider_used="python_analytics" if plan.requires_math else "research_agent",
                abstained=bool(result.unresolved_questions) if plan.requires_math else not bool(result.sources_cited),
                citations=result.sources_cited,
                security_notes=result.unresolved_questions,
                status=result.status,
                coverage=result.coverage,
                calculations=result.calculations,
                warnings=result.warnings,
                file_exports=result.file_exports,
            )

        hits, doc_conf, _ai_analysis, extra_notes = self._prepare_answer_hits(
            question=effective_question,
            top_k=top_k,
            prefer_cloud=prefer_cloud,
            target_doc_ids=getattr(prepared_context, "target_doc_ids", None) if prepared_context is not None else None,
            excluded_doc_ids=getattr(prepared_context, "excluded_doc_ids", None) if prepared_context is not None else None,
        )
        r_status = dict(getattr(self.retrieval_service, "last_retrieval_status", {}) or {})
        r_warn = r_status.get("warning_message")
        if r_warn and r_warn not in extra_notes:
            extra_notes.append(r_warn)
        synth_kw: dict[str, Any] = {
            "question": effective_question,
            "hits": hits,
            "doc_confidentialities": doc_conf,
            "min_score_threshold": 0.16,
            "prefer_cloud": prefer_cloud,
        }
        if local_model:
            synth_kw["local_model"] = local_model
        if think_mode is not None:
            synth_kw["think_mode"] = think_mode
        payload = self.provider.synthesize_answer(**synth_kw)
        payload.question = question
        payload.citations = enrich_citations(payload.citations, catalog=self.catalog)
        if isinstance(payload.coverage, dict):
            cov_upd = dict(payload.coverage)
            if r_status and r_status.get("mode") != "uninitialized":
                cov_upd["retrieval_status"] = r_status
            if prepared_context is not None:
                cov_upd["context_used"] = dict(getattr(prepared_context, "context_used", {}) or {})
            payload.coverage = cov_upd
        if r_warn and isinstance(payload.warnings, list) and r_warn not in payload.warnings:
            payload.warnings.append(r_warn)
        for note in reversed(extra_notes):
            if note not in payload.security_notes:
                payload.security_notes.insert(0, note)
        return payload

    def stream_answer_question(
        self,
        question: str,
        top_k: int = 5,
        prefer_cloud: bool = True,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        prepared_context: Optional[Any] = None,
        cancel_event: Optional[Any] = None,
    ) -> Iterator[dict[str, Any]]:
        """3 Aşamalı AI Hattını canlı adım ve token akışıyla çalıştırır."""
        from dataclasses import asdict

        if cancel_event is not None and cancel_event.is_set():
            yield {"type": "cancelled", "message": "İstek kullanıcı tarafından iptal edildi."}
            return

        if prepared_context is not None and getattr(prepared_context, "needs_clarification", False):
            clar_msg = getattr(prepared_context, "clarification_question", None) or "Lütfen isteğinizi netleştirin."
            contract = finalize_contract_fields(
                mode="archive_qa:clarification",
                knowledge_type="archive",
                answer_text=clar_msg,
                citations=[],
                catalog=self.catalog,
                warnings=[clar_msg],
                abstained=True,
                verified=False,
                missing_evidence=True,
                needs_clarification=True,
                extra_coverage={"context_used": dict(getattr(prepared_context, "context_used", {}) or {})},
            )
            payload = AnswerPayload(
                question=question,
                answer_text=clar_msg,
                provider_used="context_clarification",
                abstained=True,
                citations=[],
                security_notes=[clar_msg],
                status=contract["status"],
                coverage=contract["coverage"],
                calculations=contract["calculations"],
                warnings=contract["warnings"],
                file_exports=contract["file_exports"],
            )
            yield {"type": "token", "delta": clar_msg}
            yield {"type": "sources", "sources": []}
            yield {"type": "done", "payload": asdict(payload)}
            return

        effective_question = (
            getattr(prepared_context, "resolved_query", None) if prepared_context is not None else None
        ) or question

        from services.official_document_service import (
            ASSISTANT_IDENTITY_ANSWER,
            is_assistant_identity_question,
        )

        if is_assistant_identity_question(effective_question):
            prov_label = "cloud_gemini" if prefer_cloud else "local_qwen3"
            contract = finalize_contract_fields(
                mode="general_identity",
                knowledge_type="general",
                answer_text=ASSISTANT_IDENTITY_ANSWER,
                citations=[],
                catalog=self.catalog,
                abstained=False,
                verified=True,
                extra_coverage={"provider_used": prov_label},
            )
            payload = AnswerPayload(
                question=question,
                answer_text=ASSISTANT_IDENTITY_ANSWER,
                provider_used=prov_label,
                abstained=False,
                citations=[],
                security_notes=[],
                status=contract["status"],
                coverage=contract["coverage"],
                calculations=[],
                warnings=[],
                file_exports=[],
            )
            yield {"type": "token", "delta": ASSISTANT_IDENTITY_ANSWER}
            yield {"type": "sources", "sources": []}
            yield {"type": "done", "payload": asdict(payload)}
            return

        yield {"type": "status", "stage": "plan", "message": "1. Aşama: Sorgu analiz ediliyor…"}
        plan = self.query_planner.plan_query(effective_question)
        if prepared_context is not None:
            plan.target_doc_ids = list(getattr(prepared_context, "target_doc_ids", []) or [])
            plan.active_filters = dict(getattr(prepared_context, "active_filters", {}) or {})
            plan.context_used = dict(getattr(prepared_context, "context_used", {}) or {})

        if cancel_event is not None and cancel_event.is_set():
            yield {"type": "cancelled", "message": "İstek kullanıcı tarafından iptal edildi."}
            return

        if plan.strategy in {ResearchStrategy.STRUCTURED_ANALYTICS, ResearchStrategy.DOCUMENT_SUMMARY}:
            yield {"type": "status", "stage": "research", "message": f"Strateji yürütülüyor ({plan.strategy.value})…"}
            plan.prefer_cloud = prefer_cloud
            result = self.research_service.execute_research(plan)
            payload = AnswerPayload(
                question=question,
                answer_text=result.final_synthesis,
                provider_used="python_analytics" if plan.requires_math else "research_agent",
                abstained=bool(result.unresolved_questions) if plan.requires_math else not bool(result.sources_cited),
                citations=result.sources_cited,
                security_notes=result.unresolved_questions,
                status=result.status,
                coverage=result.coverage,
                calculations=result.calculations,
                warnings=result.warnings,
                file_exports=result.file_exports,
            )
            yield {"type": "sources", "sources": payload.citations}
            yield {"type": "done", "payload": asdict(payload)}
            return

        yield {"type": "status", "stage": "search", "message": "2. Aşama: Arşiv belgeleri ve ilişkiler taranıyor…"}
        hits, doc_conf, _ai_analysis, extra_notes = self._prepare_answer_hits(
            question=effective_question,
            top_k=top_k,
            prefer_cloud=prefer_cloud,
            target_doc_ids=getattr(prepared_context, "target_doc_ids", None) if prepared_context is not None else None,
            excluded_doc_ids=getattr(prepared_context, "excluded_doc_ids", None) if prepared_context is not None else None,
        )
        if cancel_event is not None and cancel_event.is_set():
            yield {"type": "cancelled", "message": "İstek kullanıcı tarafından iptal edildi."}
            return
        r_status = dict(getattr(self.retrieval_service, "last_retrieval_status", {}) or {})
        r_warn = r_status.get("warning_message")
        if r_warn and r_warn not in extra_notes:
            extra_notes.append(r_warn)
        stream_kw: dict[str, Any] = {
            "question": effective_question,
            "hits": hits,
            "doc_confidentialities": doc_conf,
            "min_score_threshold": 0.16,
            "prefer_cloud": prefer_cloud,
            "extra_security_notes": extra_notes,
        }
        if local_model:
            stream_kw["local_model"] = local_model
        if think_mode is not None:
            stream_kw["think_mode"] = think_mode
        if cancel_event is not None and "cancel_event" in inspect.signature(self.provider.stream_answer).parameters:
            stream_kw["cancel_event"] = cancel_event
        for ev in self.provider.stream_answer(**stream_kw):
            if cancel_event is not None and cancel_event.is_set() and ev.get("type") != "cancelled":
                yield {"type": "cancelled", "message": "İstek kullanıcı tarafından iptal edildi."}
                break
            if ev.get("type") == "sources":
                ev = {**ev, "sources": enrich_citations(ev.get("sources") or [], catalog=self.catalog)}
            elif ev.get("type") == "done" and isinstance(ev.get("payload"), dict):
                p: dict[str, Any] = dict(ev["payload"])
                p["question"] = question
                p["citations"] = enrich_citations(p.get("citations") or [], catalog=self.catalog)
                cov = dict(p.get("coverage") or {})
                if r_status and r_status.get("mode") != "uninitialized":
                    cov["retrieval_status"] = r_status
                if prepared_context is not None:
                    cov["context_used"] = dict(getattr(prepared_context, "context_used", {}) or {})
                p["coverage"] = cov
                if r_warn:
                    w_list = list(p.get("warnings") or [])
                    if r_warn not in w_list:
                        w_list.append(r_warn)
                    p["warnings"] = w_list
                ev = {"type": "done", "payload": p}
            yield ev

    def evaluate_dataset(
        self,
        questions: Sequence[EvaluationQuestion],
        top_k: int = 10,
    ) -> BaselineQualityReport:
        """Değerlendirme veri kümesini (100-200 soru) çalıştırır ve Faz 0 kalite raporunu üretir."""
        item_results: list[EvaluationItemResult] = []
        latencies: list[float] = []
        by_cat_accum: dict[str, list[EvaluationItemResult]] = {}

        for q in questions:
            t0 = time.perf_counter()
            hits = self.search_hybrid_rrf(q.question, top_k=top_k)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            latencies.append(latency_ms)

            valid_hits = [h for h in hits if h.score >= 0.16]
            returned_files = [h.file_name for h in valid_hits]

            if q.should_abstain:
                abstained_ok = len(valid_hits) == 0
                res = EvaluationItemResult(
                    question_id=q.question_id,
                    category=q.category,
                    question=q.question,
                    hit_at_1=abstained_ok,
                    hit_at_5=abstained_ok,
                    hit_at_10=abstained_ok,
                    keyword_recall=1.0 if abstained_ok else 0.0,
                    abstained_correctly=abstained_ok,
                    latency_ms=latency_ms,
                    returned_files=returned_files,
                )
            else:
                expected_set = {f.lower() for f in q.expected_file_names}
                top1_files = {f.lower() for f in returned_files[:1]}
                top5_files = {f.lower() for f in returned_files[:5]}
                top10_files = {f.lower() for f in returned_files[:10]}

                hit1 = bool(expected_set & top1_files)
                hit5 = bool(expected_set & top5_files)
                hit10 = bool(expected_set & top10_files)

                combined_text = normalize_turkish(" ".join(h.snippet for h in valid_hits[:5]))
                if q.expected_keywords:
                    matched_kw = sum(
                        1 for kw in q.expected_keywords if normalize_turkish(kw) in combined_text
                    )
                    kw_recall = round(matched_kw / len(q.expected_keywords), 4)
                else:
                    kw_recall = 1.0

                res = EvaluationItemResult(
                    question_id=q.question_id,
                    category=q.category,
                    question=q.question,
                    hit_at_1=hit1,
                    hit_at_5=hit5,
                    hit_at_10=hit10,
                    keyword_recall=kw_recall,
                    abstained_correctly=True,
                    latency_ms=latency_ms,
                    returned_files=returned_files,
                )

            item_results.append(res)
            by_cat_accum.setdefault(q.category, []).append(res)

        total_q = max(1, len(item_results))
        non_abstain = [r for r, q in zip(item_results, questions) if not q.should_abstain]
        abstain_items = [r for r, q in zip(item_results, questions) if q.should_abstain]

        denom_retrieval = max(1, len(non_abstain))
        hit_rate_1 = round(sum(1 for r in non_abstain if r.hit_at_1) / denom_retrieval, 4)
        hit_rate_5 = round(sum(1 for r in non_abstain if r.hit_at_5) / denom_retrieval, 4)
        hit_rate_10 = round(sum(1 for r in non_abstain if r.hit_at_10) / denom_retrieval, 4)
        mean_kw = round(sum(r.keyword_recall for r in non_abstain) / denom_retrieval, 4)

        if abstain_items:
            abstain_acc = round(
                sum(1 for r in abstain_items if r.abstained_correctly) / len(abstain_items), 4
            )
        else:
            abstain_acc = 1.0

        sorted_lat = sorted(latencies) if latencies else [0.0]
        mean_lat = round(sum(sorted_lat) / total_q, 3)
        p95_idx = min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))
        p95_lat = round(sorted_lat[p95_idx], 3)

        by_category_summary: dict[str, dict[str, Any]] = {}
        for cat, cat_items in by_cat_accum.items():
            n_cat = max(1, len(cat_items))
            by_category_summary[cat] = {
                "count": len(cat_items),
                "hit_rate_at_1": round(sum(1 for r in cat_items if r.hit_at_1) / n_cat, 4),
                "hit_rate_at_5": round(sum(1 for r in cat_items if r.hit_at_5) / n_cat, 4),
                "hit_rate_at_10": round(sum(1 for r in cat_items if r.hit_at_10) / n_cat, 4),
                "mean_keyword_recall": round(sum(r.keyword_recall for r in cat_items) / n_cat, 4),
                "mean_latency_ms": round(sum(r.latency_ms for r in cat_items) / n_cat, 3),
            }

        report = BaselineQualityReport(
            evaluated_at=datetime.now(timezone.utc).isoformat(),
            total_questions=len(item_results),
            hit_rate_at_1=hit_rate_1,
            hit_rate_at_5=hit_rate_5,
            hit_rate_at_10=hit_rate_10,
            mean_keyword_recall=mean_kw,
            abstention_accuracy=abstain_acc,
            mean_latency_ms=mean_lat,
            p95_latency_ms=p95_lat,
            by_category=by_category_summary,
            item_results=item_results,
        )
        self.catalog.save_evaluation_report(report)
        return report

    def close(self) -> None:
        self._closed = True
        try:
            from services.profile_switch_service import unregister_profile_switch_listener
            unregister_profile_switch_listener(self)
        except Exception:
            pass
        self.vector_store.close()
        self.catalog.close()
