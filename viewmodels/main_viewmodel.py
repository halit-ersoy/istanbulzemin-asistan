"""İstanbulzemin AI — Ana ViewModel Koordinatörü (Faz 0)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterator, Optional

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.voice_service import VoiceService
from viewmodels.archive_ops_viewmodel import ArchiveOpsViewModel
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
        allow_unrestricted_paths: bool = False,
        engine: Optional[EngineModel] = None,
        qdrant_path: Optional[Path | str] = None,
        collection_name: Optional[str] = None,
        embedding_model: Optional[str] = None,
        profile_name: Optional[str] = None,
        defer_vector_connect: bool = False,
        archive_indexing_schedule: bool = False,
        archive_daytime_throttle: bool = False,
    ) -> None:
        self._closed = False
        self._archive_indexing_schedule = archive_indexing_schedule
        self._archive_daytime_throttle = archive_daytime_throttle
        if engine is not None:
            self.engine = engine
            self.security_policy = engine.filesystem.security_policy
        else:
            self.security_policy = SecurityPolicy(
                allowed_roots=allowed_roots or [],
                allow_cloud_for_internal=allow_cloud_for_internal,
                allow_cloud_for_confidential=allow_cloud_for_confidential,
                allow_unrestricted_paths=allow_unrestricted_paths,
            )
            self.engine = EngineModel(
                security_policy=self.security_policy,
                db_path=db_path,
                qdrant_path=qdrant_path,
                collection_name=collection_name,
                embedding_model=embedding_model,
                profile_name=profile_name,
                defer_vector_connect=defer_vector_connect,
                defer_archive_vector_writes=archive_indexing_schedule or archive_daytime_throttle,
            )
        from viewmodels.source_viewmodel import SourceViewModel
        from services.auth_service import AuthService
        self.source_vm = SourceViewModel(self.engine)
        self.scan_vm = ScanViewModel(self.engine)
        self.query_vm = QueryViewModel(self.engine)
        self.eval_vm = EvaluationViewModel(self.engine)
        self.auth_vm = AuthViewModel(self.engine)
        self.auth_service = AuthService(self.engine.catalog)
        try:
            self.auth_service.ensure_initial_admin()
        except Exception:
            pass
        self.jobs_vm = JobsViewModel(self.engine)
        self.archive_ops_vm = ArchiveOpsViewModel(
            self.engine,
            indexing_schedule=self._archive_indexing_schedule,
            daytime_throttle=self._archive_daytime_throttle,
        )
        from viewmodels.mail_viewmodel import MailViewModel
        self.mail_vm = MailViewModel(self.engine)
        from services.password_vault_service import PasswordVaultService
        self.vault_service = PasswordVaultService(self.engine.catalog)
        from services.compute_service import ComputeService
        self.compute_service = ComputeService(self.engine)
        self.voice_service: VoiceService = VoiceService()
        if getattr(self.security_policy, "allowed_roots", None):
            try:
                self.archive_ops_vm.sync_allowed_roots_to_sources()
            except Exception:
                pass
        if str(getattr(self.engine.catalog, "db_path", ":memory:")) != ":memory:":
            try:
                from services.profile_switch_service import register_profile_switch_listener
                register_profile_switch_listener(self)
            except Exception:
                pass

    def start_archive_automation(self, *, run_startup_reconcile: bool = True) -> dict[str, Any]:
        """Otomatik dosya izleyici ve tek ağır alım işçisini başlatır."""
        res = self.archive_ops_vm.start_automation(run_startup_reconcile=run_startup_reconcile)
        if not self._closed and not os.getenv("PYTEST_CURRENT_TEST"):
            try:
                if getattr(self, "mail_vm", None) is not None:
                    self.mail_vm.start_worker()
            except Exception:
                pass
        return res

    def reload_runtime_profile(
        self,
        profile_path: Optional[Path | str] = None,
        profile_name: Optional[str] = None,
    ) -> dict[str, Any]:
        """Aktif profil değiştiğinde EngineModel ve alt ViewModel referanslarını yeniden yükler."""
        was_watching = bool(getattr(getattr(self, "archive_ops_vm", None), "watcher", None) and self.archive_ops_vm.watcher.is_running)
        try:
            self.archive_ops_vm.stop()
        except Exception:
            pass
        try:
            self.jobs_vm.close()
        except Exception:
            pass
        try:
            if getattr(self, "mail_vm", None) is not None:
                self.mail_vm.close()
        except Exception:
            pass
        self.engine.reload_runtime_profile(profile_path=profile_path, profile_name=profile_name)
        from viewmodels.source_viewmodel import SourceViewModel
        from viewmodels.mail_viewmodel import MailViewModel
        from services.auth_service import AuthService
        from services.compute_service import ComputeService
        from services.password_vault_service import PasswordVaultService
        self.source_vm = SourceViewModel(self.engine)
        self.scan_vm = ScanViewModel(self.engine)
        self.query_vm = QueryViewModel(self.engine)
        self.eval_vm = EvaluationViewModel(self.engine)
        self.auth_vm = AuthViewModel(self.engine)
        self.auth_service = AuthService(self.engine.catalog)
        try:
            self.auth_service.ensure_initial_admin()
        except Exception:
            pass
        self.jobs_vm = JobsViewModel(self.engine)
        self.archive_ops_vm = ArchiveOpsViewModel(
            self.engine,
            indexing_schedule=self._archive_indexing_schedule,
            daytime_throttle=self._archive_daytime_throttle,
        )
        self.mail_vm = MailViewModel(self.engine)
        self.vault_service = PasswordVaultService(self.engine.catalog)
        self.compute_service = ComputeService(self.engine)
        if getattr(self.security_policy, "allowed_roots", None):
            try:
                self.archive_ops_vm.sync_allowed_roots_to_sources()
            except Exception:
                pass
        if was_watching:
            self.archive_ops_vm.start_automation(run_startup_reconcile=True)
        if (
            not self._closed
            and not os.getenv("PYTEST_CURRENT_TEST")
            and str(getattr(self.engine.catalog, "db_path", ":memory:")) != ":memory:"
        ):
            try:
                self.mail_vm.start_worker()
            except Exception:
                pass
        return self.get_system_status()

    def get_hardware_and_compute(self, *, refresh: bool = False) -> dict[str, Any]:
        return self.compute_service.get_overview(refresh_hardware=refresh)

    def update_compute_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        return self.compute_service.update_preferences(updates)

    def get_system_status(self, *, include_archive_details: bool = True) -> dict[str, Any]:
        emb_ready = self.engine.ollama.embedding_readiness()
        runtime_profile = dict(getattr(self.engine, "runtime_profile", {}) or {})
        ollama_online = bool(emb_ready.get("service_available"))
        think_enabled = self.engine.provider.get_think_enabled()

        if include_archive_details:
            catalog_stats = self.engine.catalog.get_catalog_stats()
            vec_status = self.engine.vector_store.status(include_level_counts=False)
            dim = vec_status.get("vector_dim")
            if vec_status.get("warming_up"):
                vector_backend = f"Qdrant (hazırlanıyor) + {self.engine.ollama.embedding_model}"
            elif vec_status.get("enabled"):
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

            vs = getattr(self.engine, "vector_store", None)
            q_enabled = bool(vs and vs.enabled)
            if vec_status.get("warming_up"):
                vec_summary = {
                    "vectors_ready": False,
                    "status_code": "warming_up",
                    "status_label": "Vektör indeksi arka planda hazırlanıyor...",
                }
            else:
                vec_summary = self.engine.catalog.get_vector_verification_summary(
                    expected_model=getattr(self.engine.ollama, "embedding_model", None),
                    expected_dim=runtime_profile.get("vector_dim"),
                    expected_digest=getattr(self.engine.ollama, "expected_model_digest", None),
                    qdrant_enabled=q_enabled,
                    qdrant_points=vs.total_points() if q_enabled else 0,
                    qdrant_model=vs.collection_embedding_model() if q_enabled else None,
                    qdrant_dim=vs.collection_dim() if q_enabled else None,
                    qdrant_digest=vs.collection_model_digest() if q_enabled else None,
                )
        else:
            catalog_stats = {
                "total_documents": 0,
                "indexed_documents": 0,
                "failed_documents": 0,
                "pending_documents": 0,
                "active_chunks": 0,
            }
            vec_status = {"enabled": False}
            vector_backend = "Kısıtlı (Giriş gerekli)"
            vec_summary = {}

        return {
            "phase": "Kontrollü pilot — Faz 4-5 Qdrant + EmbeddingGemma + Research Agent aktif",
            "profile_name": runtime_profile.get("profile_name", "default"),
            "db_path": str(runtime_profile.get("db_path") or self.engine.catalog.db_path) if include_archive_details else "",
            "qdrant_path": vec_status.get("location") if include_archive_details else "",
            "collection_name": vec_status.get("collection_name") if include_archive_details else "",
            "vector_backend": vector_backend,
            "vector_store": vec_status,
            "vector_verification": vec_summary,
            "vectors_ready": bool(vec_summary.get("vectors_ready")),
            "vector_status_code": vec_summary.get("status_code") or ("restricted" if not include_archive_details else None),
            "vector_status_label": vec_summary.get("status_label") or ("Giriş gerekli" if not include_archive_details else None),
            "embedding_ready": bool(emb_ready.get("ready")),
            "embedding_model": self.engine.ollama.embedding_model,
            "embedding_digest": emb_ready.get("model_digest"),
            "embedding_query_format": emb_ready.get("query_format"),
            "embedding_document_format": emb_ready.get("document_format"),
            "last_retrieval_status": getattr(self.engine.retrieval_service, "last_retrieval_status", None),
            "deep_model": self.engine.deep_model.llm_model,
            "deep_think_enabled": self.engine.deep_model.deep_think_enabled,
            "think_enabled": think_enabled,
            "cloud_provider": (
                self.engine.provider.cloud_readiness()
                if callable(getattr(self.engine.provider, "cloud_readiness", None))
                else {"ready": False, "configured": False}
            ),
            "allow_cloud_for_internal": self.security_policy.allow_cloud_for_internal,
            "allow_cloud_for_confidential": self.security_policy.allow_cloud_for_confidential,
            "allow_unrestricted_paths": bool(getattr(self.security_policy, "allow_unrestricted_paths", False)),
            "compute": self.compute_service.preferences.to_dict(),
            "architecture": "MVVM",
            "allowed_roots": [str(p.resolve()) for p in self.security_policy.allowed_roots] if include_archive_details else [],
            "ollama_online": ollama_online,
            "catalog": catalog_stats,
        }

    def get_workspace_models(self) -> dict[str, Any]:
        provider = self.engine.provider
        cloud = provider.cloud_readiness() if callable(getattr(provider, "cloud_readiness", None)) else {}
        return {
            "think_enabled": provider.get_think_enabled(),
            "cloud_provider": {
                key: cloud[key] for key in
                ("ready", "active_backend", "model", "gemini_model", "agy_model", "configured_backend")
                if key in cloud
            },
        }

    def get_cloud_model_settings(self, *, probe_cli: bool = False) -> dict[str, Any]:
        """Bulut Gemini (REST API / Antigravity CLI) ayarlarını ve hazırlık durumunu döner."""
        return self.engine.provider.get_cloud_settings(probe_cli=probe_cli)

    def update_cloud_model_settings(
        self,
        *,
        gemini_api_key: Optional[str] = None,
        clear_api_key: bool = False,
        gemini_backend: Optional[str] = None,
        gemini_model: Optional[str] = None,
        agy_model: Optional[str] = None,
        agy_cli_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Bulut Gemini API anahtarı ve model/arka uç tercihlerini günceller."""
        return self.engine.provider.update_cloud_settings(
            gemini_api_key=gemini_api_key,
            clear_api_key=clear_api_key,
            gemini_backend=gemini_backend,
            gemini_model=gemini_model,
            agy_model=agy_model,
            agy_cli_path=agy_cli_path,
        )

    def install_antigravity_cli(self, *, force_update: bool = False) -> dict[str, Any]:
        """Antigravity CLI (`agy.exe`) ikilisini sunucuya kurar veya günceller."""
        return self.engine.provider.install_antigravity_cli(force_update=force_update)

    def test_cloud_connection(
        self,
        *,
        gemini_api_key: Optional[str] = None,
        gemini_backend: Optional[str] = None,
        gemini_model: Optional[str] = None,
        agy_model: Optional[str] = None,
    ) -> dict[str, Any]:
        """Etkin Bulut Gemini bağlantısını doğrular."""
        return self.engine.provider.test_cloud_connection(
            gemini_api_key=gemini_api_key,
            gemini_backend=gemini_backend,
            gemini_model=gemini_model,
            agy_model=agy_model,
        )

    def get_voice_status(self) -> dict[str, Any]:
        """Yerel sesli okuma (TTS) ve dikte (STT) model durumlarını döner."""
        return self.voice_service.get_status()

    def set_voice_tts_gender(self, voice_gender: str) -> dict[str, Any]:
        """Sesli okuma tonunu (kadın/erkek) kaydeder ve güncellenmiş durumu döner."""
        return self.voice_service.set_tts_voice(voice_gender)

    def get_voice_tts_sample_rate(self, voice: Optional[str] = None) -> int:
        """Seçili sesli okuma modelinin Hz örnekleme hızını döner."""
        return self.voice_service.get_tts_sample_rate(voice)

    def prepare_voice_tts(self, *, voice: Optional[str] = None) -> dict[str, Any]:
        """Sesli okuma modelini (Kadın: EMA / Clarvia, Erkek: Clarvia) indirir veya yükler."""
        return self.voice_service.prepare_tts(voice=voice)

    def delete_voice_tts(self) -> dict[str, Any]:
        """Yerel sesli okuma modelini kaldırır."""
        return self.voice_service.delete_tts()

    def prepare_voice_stt(self) -> dict[str, Any]:
        """Sesli yazma / dikte (Mihu Turkish STT) modelini indirir veya yükler."""
        return self.voice_service.prepare_stt()

    def delete_voice_stt(self) -> dict[str, Any]:
        """Yerel dikte modelini kaldırır."""
        return self.voice_service.delete_stt()

    def stream_voice_tts(self, text: str, *, voice: Optional[str] = None) -> Iterator[bytes]:
        """Metni 16-bit mono PCM akışı olarak seslendirir."""
        return self.voice_service.stream_tts(text, voice=voice)

    def speak_voice_tts_wav(self, text: str, *, voice: Optional[str] = None) -> bytes:
        """Metni WAV (audio/wav) baytları olarak seslendirir."""
        return self.voice_service.speak_tts_wav(text, voice=voice)

    def start_voice_dictation(self, sample_rate: int) -> dict[str, str]:
        """Yeni mikrofon dikte oturumu başlatır."""
        return self.voice_service.start_dictation(sample_rate)

    def transcribe_voice_dictation(self, session_key: Optional[str], pcm: Optional[bytes] = None) -> dict[str, str]:
        """Mikrofon PCM verisini çözer veya dikte oturumunu sonlandırır."""
        return self.voice_service.transcribe_dictation(session_key, pcm=pcm)

    def close(self) -> None:
        self._closed = True
        if getattr(self, "local_model_sharing", None) is not None:
            self.local_model_sharing.stop()
        try:
            from services.profile_switch_service import unregister_profile_switch_listener
            unregister_profile_switch_listener(self)
        except Exception:
            pass
        try:
            if getattr(self, "voice_service", None) is not None:
                self.voice_service.close()
        except Exception:
            pass
        try:
            if getattr(self, "archive_ops_vm", None) is not None:
                self.archive_ops_vm.stop()
        except Exception:
            pass
        try:
            if getattr(self, "mail_vm", None) is not None:
                self.mail_vm.close()
        except Exception:
            pass
        self.jobs_vm.close()
        self.engine.close()
