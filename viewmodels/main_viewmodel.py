"""İstanbulzemin AI — Ana ViewModel Koordinatörü (Faz 0)."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any, Iterator, Optional

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from viewmodels.auth_viewmodel import AuthViewModel
from viewmodels.evaluation_viewmodel import EvaluationViewModel
from viewmodels.jobs_viewmodel import JobsViewModel
from viewmodels.query_viewmodel import QueryViewModel
from viewmodels.scan_viewmodel import ScanViewModel


class MainViewModel:
    """Tüm alt ViewModel'leri ve sistem durumunu birleştiren ana MVVM koordinatörü."""

    def __init__(
        self,
        allowed_roots: Optional[list[Path]] = None,
        db_path: Path | str = ":memory:",
        allow_cloud_for_internal: bool = True,
        allow_cloud_for_confidential: bool = False,
        engine: Optional[EngineModel] = None,
        qdrant_path: Optional[Path | str] = None,
        collection_name: Optional[str] = None,
        embedding_model: Optional[str] = None,
        profile_name: Optional[str] = None,
    ) -> None:
        if engine is not None:
            self.engine = engine
            self.security_policy = engine.filesystem.security_policy
        else:
            self.security_policy = SecurityPolicy(
                allowed_roots=allowed_roots or [],
                allow_cloud_for_internal=allow_cloud_for_internal,
                allow_cloud_for_confidential=allow_cloud_for_confidential,
            )
            self.engine = EngineModel(
                security_policy=self.security_policy,
                db_path=db_path,
                qdrant_path=qdrant_path,
                collection_name=collection_name,
                embedding_model=embedding_model,
                profile_name=profile_name,
            )
        from viewmodels.source_viewmodel import SourceViewModel
        self.source_vm = SourceViewModel(self.engine)
        self.scan_vm = ScanViewModel(self.engine)
        self.query_vm = QueryViewModel(self.engine)
        self.eval_vm = EvaluationViewModel(self.engine)
        self.auth_vm = AuthViewModel(self.engine)
        self.jobs_vm = JobsViewModel(self.engine)
        if str(getattr(self.engine.catalog, "db_path", ":memory:")) != ":memory:":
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
        """Aktif profil değiştiğinde EngineModel ve alt ViewModel referanslarını yeniden yükler."""
        try:
            self.jobs_vm.close()
        except Exception:
            pass
        self.engine.reload_runtime_profile(profile_path=profile_path, profile_name=profile_name)
        from viewmodels.source_viewmodel import SourceViewModel
        self.source_vm = SourceViewModel(self.engine)
        self.scan_vm = ScanViewModel(self.engine)
        self.query_vm = QueryViewModel(self.engine)
        self.eval_vm = EvaluationViewModel(self.engine)
        self.auth_vm = AuthViewModel(self.engine)
        self.jobs_vm = JobsViewModel(self.engine)
        return self.get_system_status()

    def get_system_status(self) -> dict[str, Any]:
        catalog_stats = self.engine.catalog.get_catalog_stats()
        vec_status = self.engine.vector_store.status()
        emb_ready = self.engine.ollama.embedding_readiness()
        runtime_profile = dict(getattr(self.engine, "runtime_profile", {}) or {})
        dim = vec_status.get("vector_dim")
        if vec_status.get("enabled"):
            mode_label = {"embedded": "gömülü", "memory": "bellek", "remote": "uzak"}.get(
                vec_status.get("mode", ""), vec_status.get("mode", "")
            )
            if emb_ready.get("ready") and (dim is None or dim != self.engine.ollama.vector_dim):
                emb_label = f"{self.engine.ollama.embedding_model}"
            elif dim == self.engine.ollama.vector_dim:
                emb_label = f"deterministik hash ({dim}d)"
            elif dim:
                emb_label = f"{self.engine.ollama.embedding_model} ({dim}d)"
            else:
                emb_label = self.engine.ollama.embedding_model if emb_ready.get("ready") else "deterministik hash"
            vector_backend = f"Qdrant ({mode_label}) + {emb_label}"
        else:
            vector_backend = "SQLite / deterministik hash (Qdrant bağlı değil)"
        ollama_online = self.engine.ollama.is_available()
        local_models = self.engine.ollama.list_local_llm_models()
        think_enabled = self.engine.provider.get_think_enabled()
        return {
            "phase": "Kontrollü pilot — Faz 4-5 Qdrant + EmbeddingGemma + Research Agent aktif",
            "profile_name": runtime_profile.get("profile_name", "default"),
            "db_path": str(runtime_profile.get("db_path") or self.engine.catalog.db_path),
            "qdrant_path": vec_status.get("location"),
            "collection_name": vec_status.get("collection_name"),
            "vector_backend": vector_backend,
            "vector_store": vec_status,
            "embedding_ready": bool(emb_ready.get("ready")),
            "embedding_model": self.engine.ollama.embedding_model,
            "embedding_digest": emb_ready.get("model_digest"),
            "embedding_query_format": emb_ready.get("query_format"),
            "embedding_document_format": emb_ready.get("document_format"),
            "last_retrieval_status": getattr(self.engine.retrieval_service, "last_retrieval_status", None),
            "research_model": self.engine.provider.ollama_model,
            "deep_model": self.engine.ollama.llm_model,
            "deep_think_enabled": bool(getattr(self.engine.ollama, "deep_think_enabled", False)),
            "think_enabled": think_enabled,
            "local_models": local_models,
            "cloud_provider": self.engine.provider.cloud_readiness(),
            "allow_cloud_for_internal": self.security_policy.allow_cloud_for_internal,
            "allow_cloud_for_confidential": self.security_policy.allow_cloud_for_confidential,
            "architecture": "MVVM",
            "allowed_roots": [str(p.resolve()) for p in self.security_policy.allowed_roots],
            "ollama_online": ollama_online,
            "catalog": catalog_stats,
        }

    def get_local_models_state(self) -> dict[str, Any]:
        """Yerel Ollama sohbet modellerini ve aktif model/düşünme ayarını döner."""
        return {
            "active_model": self.engine.provider.ollama_model,
            "deep_model": self.engine.ollama.llm_model,
            "think_enabled": self.engine.provider.get_think_enabled(),
            "deep_think_enabled": bool(getattr(self.engine.ollama, "deep_think_enabled", False)),
            "ollama_online": self.engine.ollama.is_available(),
            "models": self.engine.ollama.list_local_llm_models(),
        }

    def update_local_model_settings(
        self,
        model: Optional[str] = None,
        think_enabled: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Aktif yerel modeli ve düşünme (thinking) modunu çalışma zamanında günceller."""
        if model is not None:
            clean_model = model.strip()
            if not clean_model:
                raise ValueError("Yerel model adı boş olamaz.")
            if "cloud" in clean_model.lower():
                raise ValueError("Yerel çalışma modu için bulut modeli seçilemez.")
            self.engine.provider.ollama_model = clean_model
            self.engine.ollama.llm_model = clean_model
        if think_enabled is not None:
            self.engine.provider.think_enabled = bool(think_enabled)
        state = self.get_local_models_state()
        state["message"] = (
            f"Yerel model: {state['active_model']} · "
            f"Düşünme modu: {'Açık' if state['think_enabled'] else 'Kapalı'}"
        )
        return state

    def pull_local_model(self, reference: str) -> dict[str, Any]:
        """HuggingFace bağlantısı veya Ollama adıyla yeni yerel modeli indirir."""
        res = self.engine.ollama.pull_model(reference, stream=False)
        state = self.get_local_models_state()
        pulled_model = str(res.get("model") or reference)
        return {
            **state,
            "pulled_model": pulled_model,
            "status": res.get("status", "success"),
            "percent": 100.0,
            "message": f"Model indirildi ve kullanıma hazır: {pulled_model}",
        }

    def stream_pull_local_model(
        self,
        reference: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> Iterator[dict[str, Any]]:
        """HuggingFace bağlantısı veya Ollama adıyla model indirme ilerlemesini akışla döner."""
        for ev in self.engine.ollama.stream_pull_model(reference, cancel_event=cancel_event):
            if ev.get("type") == "done":
                state = self.get_local_models_state()
                pulled_model = str(ev.get("model") or reference)
                yield {
                    **ev,
                    **state,
                    "pulled_model": pulled_model,
                    "message": f"Model indirildi ve kullanıma hazır: {pulled_model}",
                }
            else:
                yield ev

    def delete_local_model(self, model_name: str) -> dict[str, Any]:
        """Kurulu yerel modeli siler; aktif model silindiyse kalan ilk modele geçer."""
        clean_target = str(model_name or "").strip()
        del_res = self.engine.ollama.delete_model(clean_target)
        remaining = [
            m
            for m in (del_res.get("models") or [])
            if not self.engine.ollama._model_matches(str(m.get("name") or ""), clean_target)
        ]
        fallback_name = str(remaining[0].get("name") or "") if remaining else ""
        switched = False
        if self.engine.ollama._model_matches(self.engine.provider.ollama_model, clean_target):
            self.engine.provider.ollama_model = fallback_name
            switched = True
        if self.engine.ollama._model_matches(self.engine.ollama.llm_model, clean_target):
            self.engine.ollama.llm_model = fallback_name
            switched = True
        state = self.get_local_models_state()
        msg = f"Model sistemden kaldırıldı: {clean_target}"
        if switched and state.get("active_model"):
            msg += f" · Aktif model '{state['active_model']}' olarak güncellendi."
        return {
            **state,
            "deleted": True,
            "deleted_model": clean_target,
            "switched_active": switched,
            "message": msg,
        }

    def close(self) -> None:
        self.jobs_vm.close()
        self.engine.close()
