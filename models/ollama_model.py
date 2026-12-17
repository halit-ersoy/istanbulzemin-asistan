"""İstanbulzemin AI — Yerel Yapay Zekâ (Ollama + Qwen3 / EmbeddingGemma) Modeli."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from urllib.parse import urlparse
import math
import re
from typing import Any, Callable, Iterator, Optional, Sequence

import httpx

from models.catalog_model import normalize_turkish
from models.settings_model import DEFAULT_DEEP_ANALYSIS_MODEL, resolve_ollama_models_dir

_ORIGINAL_HTTPX_GET = httpx.get
_ORIGINAL_HTTPX_POST = httpx.post
QUERY_EMBED_CACHE_TTL_SEC = 1800.0
QUERY_EMBED_CACHE_MAX_SIZE = 512


class LocalModelUnavailable(RuntimeError):
    """Local service is offline; queued work must not consume retry budgets."""


class LocalModelCancelled(RuntimeError):
    """Active generation aborted by cooperative stop signal."""


class OperationPausedError(InterruptedError):
    """Arşiv işlemi veya embedding akışı kullanıcı isteğiyle duraklatıldı."""


class OllamaModel:
    """Yerel Ollama sunucusuyla iletişim ve çevrimdışı yedek (fallback) embedding katmanı."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        llm_model: str = DEFAULT_DEEP_ANALYSIS_MODEL,
        embedding_model: str = "embeddinggemma",
        vector_dim: int = 512,
        timeout_sec: float = 300.0,
        expected_model_digest: Optional[str] = None,
    ) -> None:
        self.base_url = os.environ.get("ISTANBULZEMIN_OLLAMA_URL", base_url).rstrip("/")
        parsed = urlparse(self.base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or parsed.username or parsed.password:
            raise ValueError("Embedding motoru yalnızca localhost Ollama adresine bağlanabilir.")
        self.llm_model = llm_model.strip()
        if "cloud" in self.llm_model.lower():
            raise ValueError("Anlamlandırma için bulut modeli kullanılamaz.")
        self.embedding_model = (os.environ.get("ISTANBULZEMIN_EMBEDDING_MODEL") or "").strip() or embedding_model
        if "cloud" in self.embedding_model.lower():
            raise ValueError("Vektörleştirme için bulut modeli kullanılamaz.")
        self.vector_dim = vector_dim
        self.timeout_sec = timeout_sec
        self.deep_think_enabled: bool = False
        self.embedding_device: str = (os.getenv("ISTANBULZEMIN_EMBEDDING_DEVICE", "auto") or "auto").strip().lower()
        self.llm_device: str = (os.getenv("ISTANBULZEMIN_DEEP_ANALYSIS_DEVICE", "auto") or "auto").strip().lower()
        self.expected_model_digest: Optional[str] = (
            str(expected_model_digest).strip() if expected_model_digest and str(expected_model_digest).strip() else None
        )
        self.last_embedding_dim: Optional[int] = None
        self.last_embed_model_used: Optional[str] = None
        self.last_embed_model_digest: Optional[str] = None
        self.last_embed_used_fallback: bool = False
        self.last_generation_metrics: dict[str, Any] = {}
        self._cached_live_digest: Optional[str] = None
        self._cached_live_digest_model: Optional[str] = None
        self._cached_live_digest_at: float = 0.0
        self._model_ctx_cache: dict[str, int] = {}
        self._stop_check_local = threading.local()
        self._stream_progress_local = threading.local()
        self._interactive_cond = threading.Condition()
        self._interactive_query_depth: int = 0
        self._query_embed_lock = threading.Lock()
        self._query_embed_cache: OrderedDict[tuple[str, str, str, str], tuple[float, list[float], str]] = OrderedDict()
        self._query_embed_ttl_sec: float = QUERY_EMBED_CACHE_TTL_SEC
        self._query_embed_max_size: int = QUERY_EMBED_CACHE_MAX_SIZE
        self.query_embed_cache_hits: int = 0
        self.query_embed_cache_misses: int = 0

    @staticmethod
    def device_to_num_gpu(device: Optional[str]) -> Optional[int]:
        clean = str(device or "auto").strip().lower()
        if clean == "cpu":
            return 0
        if clean in {"gpu", "cuda"}:
            return 999
        return None

    @contextmanager
    def bind_stop_check(self, stop_fn: Optional[Callable[[], bool]]):
        prev = getattr(self._stop_check_local, "fn", None)
        self._stop_check_local.fn = stop_fn
        try:
            yield
        finally:
            self._stop_check_local.fn = prev

    @contextmanager
    def bind_stream_progress(self, progress_fn: Optional[Callable[[dict[str, Any]], None]]):
        prev = getattr(self._stream_progress_local, "fn", None)
        self._stream_progress_local.fn = progress_fn
        try:
            yield
        finally:
            self._stream_progress_local.fn = prev

    @property
    def interactive_query_active(self) -> bool:
        return self._interactive_query_depth > 0

    @contextmanager
    def interactive_query_priority(self) -> Iterator[None]:
        """Kaynak araştırması ve sohbet sorgularının arka plan vektörleme ile çakışmadan öncelik almasını sağlar."""
        with self._interactive_cond:
            self._interactive_query_depth += 1
        try:
            yield
        finally:
            with self._interactive_cond:
                self._interactive_query_depth = max(0, self._interactive_query_depth - 1)
                self._interactive_cond.notify_all()

    @staticmethod
    def is_embeddinggemma2_model(model_name: Optional[str]) -> bool:
        low = str(model_name or "").strip().lower()
        return "embeddinggemma-2" in low or "embeddinggemma2" in low

    @staticmethod
    def normalize_embedding_model_name(model_name: Optional[str]) -> str:
        clean = str(model_name or "").strip().lower()
        if not clean:
            return ""
        if ":" not in clean and not clean.startswith("deterministic-hash-"):
            return f"{clean}:latest"
        return clean

    @classmethod
    def embedding_models_match(cls, model_a: Optional[str], model_b: Optional[str]) -> bool:
        a = cls.normalize_embedding_model_name(model_a)
        b = cls.normalize_embedding_model_name(model_b)
        if not a or not b:
            return False
        return a == b

    @classmethod
    def embedding_input_formats(cls, model_name: Optional[str]) -> dict[str, str]:
        if cls.is_embeddinggemma2_model(model_name):
            return {
                "query": "task: search result | query: {query}",
                "document": "title: {title} | text: {content}",
            }
        return {
            "query": "{query}",
            "document": "{content}",
        }

    def format_embedding_inputs(
        self,
        texts: list[str],
        input_role: str = "document",
        titles: Optional[Sequence[Optional[str]]] = None,
    ) -> list[str]:
        """Girdileri aktif modele uygun öneklerle yalnızca bir kez biçimlendirir."""
        if not self.is_embeddinggemma2_model(self.embedding_model):
            return [t if (t and t.strip()) else " " for t in texts]

        role = "query" if str(input_role).strip().lower() == "query" else "document"
        formatted: list[str] = []
        for idx, raw in enumerate(texts):
            body = str(raw or "").strip() or " "
            low_body = body.lstrip().lower()
            if role == "query":
                if low_body.startswith("task:") and "| query:" in low_body:
                    formatted.append(body)
                else:
                    formatted.append(f"task: search result | query: {body}")
            else:
                if (low_body.startswith("title:") and "| text:" in low_body) or (
                    low_body.startswith("task:") and "| query:" in low_body
                ):
                    formatted.append(body)
                else:
                    raw_title = titles[idx] if (titles is not None and idx < len(titles)) else None
                    clean_title = " ".join(str(raw_title or "").split())[:180] or "none"
                    formatted.append(f"title: {clean_title} | text: {body}")
        return formatted

    @staticmethod
    def _validate_dense_vectors(vectors: Sequence[Sequence[float]]) -> int:
        if not vectors:
            raise ValueError("Ollama boş vektör listesi döndürdü.")
        expected_dim: Optional[int] = None
        for vec in vectors:
            if not isinstance(vec, Sequence) or not vec:
                raise ValueError("Ollama boş vektör döndürdü.")
            if expected_dim is None:
                expected_dim = len(vec)
            elif len(vec) != expected_dim:
                raise ValueError("Ollama tutarsız vektör boyutu döndürdü.")
            sq_norm = 0.0
            for val in vec:
                fval = float(val)
                if not math.isfinite(fval):
                    raise ValueError("Ollama sonlu olmayan embedding değeri döndürdü.")
                sq_norm += fval * fval
            if sq_norm <= 1e-12:
                raise ValueError("Ollama sıfır normlu embedding vektörü döndürdü.")
        return int(expected_dim or 0)

    @staticmethod
    def _model_matches(installed_name: str, target_model: str) -> bool:
        if not installed_name or not target_model:
            return False
        if installed_name == target_model:
            return True
        if ":" not in target_model and installed_name == f"{target_model}:latest":
            return True
        return False

    def _is_port_reachable(self, timeout: float = 0.08) -> bool:
        """Yerel loopback Ollama portunun açık olup olmadığını hızlı TCP yoklamasıyla denetler."""
        parsed = urlparse(self.base_url)
        host = parsed.hostname or "127.0.0.1"
        port = int(parsed.port or 11434)
        probe_timeout = min(max(0.02, float(timeout)), 0.1)
        try:
            with socket.create_connection((host, port), timeout=probe_timeout):
                return True
        except OSError:
            return False

    def _fetch_tags(self, timeout: float = 2.0) -> Optional[list[dict[str, Any]]]:
        if httpx.get is _ORIGINAL_HTTPX_GET and not self._is_port_reachable(timeout=min(float(timeout), 0.08)):
            return None
        try:
            resp = httpx.get(f"{self.base_url}/api/tags", timeout=timeout, trust_env=False)
            if resp.status_code != 200:
                return None
            models = resp.json().get("models", [])
            return models if isinstance(models, list) else []
        except Exception:
            return None

    def is_available(self) -> bool:
        return self._fetch_tags(timeout=1.5) is not None

    def is_embedding_available(self) -> bool:
        models = self._fetch_tags(timeout=2.0)
        if not models:
            return False
        return any(
            self._model_matches(str(m.get("name") or m.get("model") or ""), self.embedding_model)
            for m in models
        )

    def get_live_embedding_digest(self, force_refresh: bool = False, cache_ttl_sec: float = 5.0) -> Optional[str]:
        """Aktif embedding modelinin canlı Ollama digest değerini (TTL önbellekli olarak) döner."""
        import time
        now = time.monotonic()
        if (
            not force_refresh
            and self._cached_live_digest is not None
            and self._cached_live_digest_model == self.embedding_model
            and (now - self._cached_live_digest_at) <= max(0.0, cache_ttl_sec)
        ):
            return self._cached_live_digest

        models = self._fetch_tags(timeout=2.5)
        if not models:
            return None
        match = next(
            (
                m for m in models
                if self._model_matches(str(m.get("name") or m.get("model") or ""), self.embedding_model)
            ),
            None,
        )
        digest = str(match.get("digest")).strip() if (match and match.get("digest")) else None
        self._cached_live_digest = digest
        self._cached_live_digest_model = self.embedding_model
        self._cached_live_digest_at = now
        return digest

    def invalidate_digest_cache(self) -> None:
        self._cached_live_digest = None
        self._cached_live_digest_model = None
        self._cached_live_digest_at = 0.0

    def embedding_readiness(self) -> dict[str, Any]:
        """Yerel embedding modelinin ve profil meta bilgisinin hazır olup olmadığını raporlar."""
        import time
        formats = self.embedding_input_formats(self.embedding_model)
        base_profile = {
            "model": self.embedding_model,
            "normalized_model": self.normalize_embedding_model_name(self.embedding_model),
            "expected_model_digest": self.expected_model_digest,
            "query_format": formats["query"],
            "document_format": formats["document"],
            "uses_task_prefixes": self.is_embeddinggemma2_model(self.embedding_model),
            "output_dim": getattr(self, "last_embedding_dim", None),
        }
        models = self._fetch_tags(timeout=2.0)
        if models is None:
            return {
                **base_profile,
                "ready": False,
                "service_available": False,
                "model_digest": None,
                "message": "Yerel Ollama servisine erişilemiyor.",
            }
        match = next(
            (
                m for m in models
                if self._model_matches(str(m.get("name") or m.get("model") or ""), self.embedding_model)
            ),
            None,
        )
        live_digest = str(match.get("digest")).strip() if (match and match.get("digest")) else None
        self._cached_live_digest = live_digest
        self._cached_live_digest_model = self.embedding_model
        self._cached_live_digest_at = time.monotonic()
        return {
            **base_profile,
            "ready": match is not None,
            "service_available": True,
            "model_digest": live_digest,
            "size_bytes": match.get("size") if match else None,
            "message": "Yerel embedding modeli hazır." if match else "Seçilen embedding modeli yerelde yüklü değil.",
        }

    def probe_embedding_profile(self, sample_texts: Optional[list[str]] = None) -> dict[str, Any]:
        """Küçük bir embedding isteğiyle model digest'ini, gerçek çıktı boyutunu ve norm/sonluluk kontrolünü doğrular."""
        readiness = self.embedding_readiness()
        samples = sample_texts or ["Sondaj logu", "Zemin etüt raporu"]
        if not readiness["ready"]:
            return {**readiness, "probe_ok": False, "error": readiness["message"]}
        try:
            vectors, model_used = self.embed_texts(
                samples,
                use_remote_if_available=True,
                batch_size=len(samples),
                input_role="document",
            )
            if model_used.startswith("deterministic-hash-"):
                return {**readiness, "probe_ok": False, "error": "Yerel model yerine hash yedeğine düşüldü."}
            dim = self._validate_dense_vectors(vectors)
            self.last_embedding_dim = dim
            self.last_embedding_profile = {
                "model": self.embedding_model,
                "model_digest": readiness.get("model_digest"),
                "output_dim": dim,
                "query_format": readiness["query_format"],
                "document_format": readiness["document_format"],
            }
            return {
                **readiness,
                "output_dim": dim,
                "probe_ok": True,
                "sample_count": len(vectors),
                "finite_ok": True,
                "nonzero_norm_ok": True,
            }
        except Exception as exc:
            return {**readiness, "probe_ok": False, "error": str(exc)}

    def readiness(self) -> dict[str, Any]:
        """Report local service and model availability without consuming queued jobs."""
        try:
            if httpx.get is _ORIGINAL_HTTPX_GET and not self._is_port_reachable(timeout=0.08):
                raise httpx.ConnectError("Yerel Ollama portu kapalı.")
            response = httpx.get(f"{self.base_url}/api/tags", timeout=5.0, trust_env=False)
            response.raise_for_status()
            models = response.json().get("models", [])
            match = next(
                (m for m in models if self._model_matches(str(m.get("name") or m.get("model") or ""), self.llm_model)),
                None,
            )
            emb_match = next(
                (m for m in models if self._model_matches(str(m.get("name") or m.get("model") or ""), self.embedding_model)),
                None,
            )
            formats = self.embedding_input_formats(self.embedding_model)
            return {
                "ready": match is not None,
                "service_available": True,
                "model": self.llm_model,
                "model_digest": match.get("digest") if match else None,
                "embedding_model": self.embedding_model,
                "embedding_ready": emb_match is not None,
                "embedding_digest": emb_match.get("digest") if emb_match else None,
                "embedding_query_format": formats["query"],
                "embedding_document_format": formats["document"],
                "message": "Yerel model hazır." if match else "Seçilen model yerelde yüklü değil.",
            }
        except (httpx.HTTPError, ValueError):
            formats = self.embedding_input_formats(self.embedding_model)
            return {
                "ready": False,
                "service_available": False,
                "model": self.llm_model,
                "embedding_model": self.embedding_model,
                "embedding_ready": False,
                "embedding_digest": None,
                "embedding_query_format": formats["query"],
                "embedding_document_format": formats["document"],
                "message": "Yerel Ollama servisine erişilemiyor.",
            }

    @staticmethod
    def _is_chat_llm_entry(entry: dict[str, Any]) -> bool:
        name = str(entry.get("name") or entry.get("model") or "").strip()
        if not name:
            return False
        low = name.lower()
        if "cloud" in low:
            return False
        caps = [str(c).lower() for c in (entry.get("capabilities") or []) if c]
        if caps:
            if "embedding" in caps and "completion" not in caps:
                return False
            return "completion" in caps or "tools" in caps or "thinking" in caps
        embed_hints = ("embed", "nomic-embed", "bge-", "mxbai-embed", "embeddinggemma")
        return not any(h in low for h in embed_hints)

    @staticmethod
    def infer_family_max_context(model_name: Optional[str]) -> int:
        """Model ailesine göre güvenli varsayılan maksimum bağlam uzunluğunu döner."""
        low = str(model_name or "").strip().lower()
        if "qwen3.6" in low or "35b-a3b" in low or "qwen35moe" in low:
            return 262144
        if "qwen3.5" in low or "qwen3" in low:
            return 131072
        return 65536

    @staticmethod
    def _extract_context_length_from_show(show_payload: Any) -> Optional[int]:
        """Ollama /api/show yanıtındaki model_info içinden *.context_length değerini ayıklar."""
        if not isinstance(show_payload, dict):
            return None
        model_info = show_payload.get("model_info")
        if isinstance(model_info, dict):
            for k, v in model_info.items():
                k_low = str(k or "").strip().lower()
                if k_low == "context_length" or k_low.endswith(".context_length"):
                    try:
                        val = int(v)
                        if val > 0:
                            return val
                    except (TypeError, ValueError):
                        continue
        direct: Any = show_payload.get("context_length")
        if direct is not None:
            try:
                val = int(direct)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                pass
        return None

    def get_model_max_context(
        self,
        model_name: Optional[str] = None,
        force_refresh: bool = False,
    ) -> int:
        """Modelin doğal maksimum bağlam uzunluğunu (/api/show + önbellek) döner."""
        target = str(model_name or self.llm_model or "").strip()
        if not target:
            return 65536
        cache_key = target.lower()
        if not force_refresh and cache_key in self._model_ctx_cache:
            return self._model_ctx_cache[cache_key]

        fallback_ctx = self.infer_family_max_context(target)
        resolved: Optional[int] = None
        try:
            if httpx.post is _ORIGINAL_HTTPX_POST and not self._is_port_reachable(timeout=0.08):
                raise httpx.ConnectError("Yerel Ollama portu kapalı.")
            resp = httpx.post(
                f"{self.base_url}/api/show",
                json={"model": target},
                timeout=httpx.Timeout(2.0, connect=0.2),
                trust_env=False,
            )
            if resp.status_code == 200:
                resolved = self._extract_context_length_from_show(resp.json())
        except Exception:
            resolved = None

        final_ctx = resolved if (resolved and resolved >= 2048) else fallback_ctx
        self._model_ctx_cache[cache_key] = final_ctx
        return final_ctx

    def _resolve_model_max_context_runtime(self, model_name: Optional[str] = None) -> int:
        """Çalışma zamanında veya pytest altında yan etkisiz maksimum bağlam çözümü."""
        target = str(model_name or self.llm_model or "").strip()
        if not target:
            return 65536
        cache_key = target.lower()
        if cache_key in self._model_ctx_cache:
            return self._model_ctx_cache[cache_key]
        if os.getenv("PYTEST_CURRENT_TEST"):
            return self.infer_family_max_context(target)
        return self.get_model_max_context(target)

    def fallback_local_llm_models(self) -> list[dict[str, Any]]:
        """Ollama çevrimdışıyken ağ çağrısı yapmadan varsayılan yerel model bilgisini döner."""
        if self.llm_model and "cloud" not in self.llm_model.lower():
            fallback_ctx = self.infer_family_max_context(self.llm_model)
            return [
                {
                    "name": self.llm_model,
                    "size_bytes": 0,
                    "size_gb": None,
                    "parameter_size": "",
                    "quantization": "",
                    "family": "",
                    "max_context": fallback_ctx,
                    "context_length": fallback_ctx,
                    "supports_thinking": "qwen3" in self.llm_model.lower(),
                }
            ]
        return []

    def list_local_llm_models(self) -> list[dict[str, Any]]:
        """Yerel Ollama'da kurulu sohbet/akıl yürütme modellerini (embedding ve bulut hariç) listeler."""
        raw_models = self._fetch_tags(timeout=2.5)
        return self._describe_local_llm_models(raw_models, probe_context=True)

    def get_startup_model_inventory(self) -> tuple[bool, list[dict[str, Any]]]:
        raw_models = self._fetch_tags(timeout=1.5)
        return raw_models is not None, self._describe_local_llm_models(raw_models, probe_context=False)

    def _describe_local_llm_models(
        self, raw_models: Optional[list[dict[str, Any]]], *, probe_context: bool,
    ) -> list[dict[str, Any]]:
        if raw_models is None:
            return self.fallback_local_llm_models()
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        use_live_show = probe_context and (
            not os.getenv("PYTEST_CURRENT_TEST") or httpx.post is not _ORIGINAL_HTTPX_POST
        )
        if use_live_show:
            describe_context = self.get_model_max_context
        elif probe_context:
            describe_context = self._resolve_model_max_context_runtime
        else:
            describe_context = self.infer_family_max_context
        if raw_models:
            for entry in raw_models:
                if not isinstance(entry, dict) or not self._is_chat_llm_entry(entry):
                    continue
                name = str(entry.get("name") or entry.get("model") or "").strip()
                if not name or name in seen:
                    continue
                seen.add(name)
                details = entry.get("details") if isinstance(entry.get("details"), dict) else {}
                caps = [str(c).lower() for c in (entry.get("capabilities") or []) if c]
                size_bytes = int(entry.get("size") or 0)
                entry_ctx = entry.get("max_context") or entry.get("context_length")
                if entry_ctx:
                    try:
                        max_ctx = max(2048, int(entry_ctx))
                    except (TypeError, ValueError):
                        max_ctx = describe_context(name)
                else:
                    max_ctx = describe_context(name)
                items.append(
                    {
                        "name": name,
                        "size_bytes": size_bytes,
                        "size_gb": round(size_bytes / (1024 ** 3), 2) if size_bytes > 0 else None,
                        "parameter_size": str(details.get("parameter_size") or ""),
                        "quantization": str(details.get("quantization_level") or ""),
                        "family": str(details.get("family") or ""),
                        "max_context": max_ctx,
                        "context_length": max_ctx,
                        "supports_thinking": ("thinking" in caps) or ("qwen3" in name.lower()) or ("deepseek-r1" in name.lower()),
                    }
                )
        if self.llm_model and self.llm_model not in seen and "cloud" not in self.llm_model.lower():
            fallback_ctx = (
                self._resolve_model_max_context_runtime(self.llm_model) if probe_context
                else self.infer_family_max_context(self.llm_model)
            )
            items.append(
                {
                    "name": self.llm_model,
                    "size_bytes": 0,
                    "size_gb": None,
                    "parameter_size": "",
                    "quantization": "",
                    "family": "",
                    "max_context": fallback_ctx,
                    "context_length": fallback_ctx,
                    "supports_thinking": "qwen3" in self.llm_model.lower(),
                }
            )
        items.sort(key=lambda m: m["name"].lower())
        return items

    def embed_texts(
        self,
        texts: list[str],
        use_remote_if_available: bool = True,
        batch_size: int = 64,
        input_role: str = "document",
        titles: Optional[Sequence[Optional[str]]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> tuple[list[list[float]], str]:
        """Metin listesi için toplu yoğun vektör üretir; model yoksa deterministik hash yedeğine düşer."""
        if not texts:
            return [], "none"

        def _check_pause() -> None:
            if cancel_check is not None and cancel_check():
                raise OperationPausedError("Arşiv işlemi kullanıcı tarafından duraklatıldı.")

        def _yield_for_interactive_query() -> None:
            _check_pause()
            if cancel_check is None:
                return
            cond = getattr(self, "_interactive_cond", None)
            if cond is None:
                return
            if getattr(self, "_interactive_query_depth", 0) <= 0:
                return
            with cond:
                deadline = time.monotonic() + 2.5
                while getattr(self, "_interactive_query_depth", 0) > 0:
                    _check_pause()
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    cond.wait(timeout=min(0.15, rem))

        _check_pause()

        if use_remote_if_available and self.is_available():
            try:
                all_vectors: list[list[float]] = []
                safe_batch = max(1, batch_size)
                if cancel_check is not None:
                    safe_batch = min(safe_batch, 8)
                expected_dim: Optional[int] = None
                keep_alive = os.getenv("ISTANBULZEMIN_OLLAMA_KEEP_ALIVE", "30m").strip() or "30m"
                prepared_inputs = self.format_embedding_inputs(texts, input_role=input_role, titles=titles)
                emb_num_gpu = self.device_to_num_gpu(getattr(self, "embedding_device", "auto"))

                def _embed_chunk(chunk_items: list[str]) -> list[list[float]]:
                    nonlocal expected_dim
                    last_err: Optional[Exception] = None
                    for attempt in range(2):
                        _check_pause()
                        try:
                            embed_payload: dict[str, Any] = {
                                "model": self.embedding_model,
                                "input": chunk_items,
                                "keep_alive": keep_alive,
                            }
                            if emb_num_gpu is not None:
                                embed_payload["options"] = {"num_gpu": emb_num_gpu}
                            resp = httpx.post(
                                f"{self.base_url}/api/embed",
                                json=embed_payload,
                                timeout=httpx.Timeout(self.timeout_sec, connect=5.0),
                                trust_env=False,
                            )
                            if resp.status_code == 200:
                                data = resp.json()
                                embs = data.get("embeddings")
                                if not isinstance(embs, list) or len(embs) != len(chunk_items):
                                    raise ValueError("Ollama /api/embed eksik vektör döndürdü.")
                                batch_vecs: list[list[float]] = []
                                for vec in embs:
                                    row_vec: list[float] = []
                                    row_vec.extend(float(x) for x in vec)
                                    batch_vecs.append(row_vec)
                                batch_dim = self._validate_dense_vectors(batch_vecs)
                                if expected_dim is None:
                                    expected_dim = batch_dim
                                elif batch_dim != expected_dim:
                                    raise ValueError("Ollama /api/embed tutarsız boyut döndürdü.")
                                return batch_vecs
                            if resp.status_code == 404 and "model" not in resp.text.lower():
                                out_vecs: list[list[float]] = []
                                for item in chunk_items:
                                    _check_pause()
                                    single_payload: dict[str, Any] = {
                                        "model": self.embedding_model,
                                        "prompt": item,
                                        "keep_alive": keep_alive,
                                    }
                                    if emb_num_gpu is not None:
                                        single_payload["options"] = {"num_gpu": emb_num_gpu}
                                    single = httpx.post(
                                        f"{self.base_url}/api/embeddings",
                                        json=single_payload,
                                        timeout=httpx.Timeout(self.timeout_sec, connect=5.0),
                                        trust_env=False,
                                    )
                                    single.raise_for_status()
                                    vec = single.json().get("embedding")
                                    if not isinstance(vec, list) or not vec:
                                        raise ValueError("Ollama /api/embeddings boş vektör döndürdü.")
                                    float_vec: list[float] = []
                                    float_vec.extend(float(x) for x in vec)
                                    self._validate_dense_vectors([float_vec])
                                    out_vecs.append(float_vec)
                                return out_vecs
                            last_err = ValueError(f"Ollama embed HTTP {resp.status_code}: {resp.text[:200]}")
                        except OperationPausedError:
                            raise
                        except Exception as exc:
                            last_err = exc
                    if len(chunk_items) > 16:
                        mid = max(1, len(chunk_items) // 2)
                        return _embed_chunk(chunk_items[:mid]) + _embed_chunk(chunk_items[mid:])
                    if len(chunk_items) > 1:
                        out_vecs = []
                        for single_item in chunk_items:
                            _check_pause()
                            out_vecs.extend(_embed_chunk([single_item]))
                        return out_vecs
                    raise last_err or ValueError("Ollama embed başarısız.")

                for start in range(0, len(prepared_inputs), safe_batch):
                    _yield_for_interactive_query()
                    chunk = prepared_inputs[start:start + safe_batch]
                    all_vectors.extend(_embed_chunk(chunk))

                _check_pause()
                if len(all_vectors) == len(texts):
                    self.last_embedding_dim = len(all_vectors[0]) if all_vectors else None
                    self.last_embed_model_used = self.embedding_model
                    self.last_embed_model_digest = self.get_live_embedding_digest()
                    self.last_embed_used_fallback = False
                    return all_vectors, self.embedding_model
            except OperationPausedError:
                raise
            except Exception:
                pass

        _check_pause()
        fallback_label = f"deterministic-hash-{self.vector_dim}"
        self.last_embed_model_used = fallback_label
        self.last_embed_model_digest = None
        self.last_embed_used_fallback = True
        return (
            [self._deterministic_hash_embedding(t, self.vector_dim) for t in texts],
            fallback_label,
        )

    def embed_text(
        self,
        text: str,
        use_remote_if_available: bool = True,
        input_role: str = "document",
        title: Optional[str] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[float]:
        """Metin için yoğun vektör üretir; Ollama/embedding modeli kapalıysa deterministik n-gram hashing vektörü döner."""
        role_norm = str(input_role or "document").strip().lower()
        can_cache_query = (
            role_norm == "query"
            and use_remote_if_available
            and cancel_check is None
            and "embed_texts" not in self.__dict__
            and httpx.post is _ORIGINAL_HTTPX_POST
            and bool(text and text.strip())
        )
        cache_key = (self.base_url, self.embedding_model, str(title or ""), text.strip())
        if can_cache_query:
            now_m = time.monotonic()
            with self._query_embed_lock:
                cached = self._query_embed_cache.get(cache_key)
                if cached is not None:
                    if (now_m - cached[0]) <= float(getattr(self, "_query_embed_ttl_sec", QUERY_EMBED_CACHE_TTL_SEC)):
                        self._query_embed_cache.move_to_end(cache_key)
                        self.query_embed_cache_hits += 1
                        vec_copy, model_used = list(cached[1]), cached[2]
                        self.last_embed_model_used = model_used
                        self.last_embed_used_fallback = False
                        return vec_copy
                    self._query_embed_cache.pop(cache_key, None)
                self.query_embed_cache_misses += 1

        if self.is_embeddinggemma2_model(self.embedding_model):
            vectors, model_used = self.embed_texts(
                [text],
                use_remote_if_available=use_remote_if_available,
                batch_size=1,
                input_role=input_role,
                titles=[title] if title is not None else None,
                cancel_check=cancel_check,
            )
        else:
            vectors, model_used = self.embed_texts(
                [text],
                use_remote_if_available=use_remote_if_available,
                batch_size=1,
                input_role=input_role,
                cancel_check=cancel_check,
            )
        self.last_embed_model_used = model_used
        used_fallback = str(model_used or "").startswith("deterministic-hash-")
        self.last_embed_used_fallback = used_fallback
        if can_cache_query and not used_fallback and vectors and vectors[0]:
            now_m = time.monotonic()
            max_entries = max(1, int(getattr(self, "_query_embed_max_size", QUERY_EMBED_CACHE_MAX_SIZE)))
            with self._query_embed_lock:
                self._query_embed_cache[cache_key] = (now_m, list(vectors[0]), str(model_used or ""))
                self._query_embed_cache.move_to_end(cache_key)
                while len(self._query_embed_cache) > max_entries:
                    self._query_embed_cache.popitem(last=False)
        return vectors[0]

    @staticmethod
    def _deterministic_hash_embedding(text: str, dim: int = 512) -> list[float]:
        """Kelime ve 5-gram tabanlı normalize edilmiş deterministik vektör."""
        stopwords = {
            "nedir", "kimdir", "kactir", "kac", "ne", "kadar", "olarak", "gore", "olan",
            "hangi", "nasil", "icin", "ile", "ve", "veya", "bu", "bir", "mi", "mu", "midir",
        }
        norm = normalize_turkish(text)
        tokens = [t for t in re.findall(r"[a-z0-9]+", norm) if len(t) >= 2 and t not in stopwords]
        vec = [0.0] * dim
        if not tokens:
            return vec

        features: list[tuple[str, float]] = []
        for tok in tokens:
            features.append((f"w:{tok}", 2.5))
            if len(tok) >= 5:
                features.append((f"p:{tok[:5]}", 1.0))

        for feat, weight in features:
            digest = hashlib.md5(feat.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "little") % dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * weight

        norm_val = math.sqrt(sum(v * v for v in vec))
        if norm_val > 1e-9:
            vec = [round(v / norm_val, 6) for v in vec]
        return vec

    @staticmethod
    def cosine_similarity(v1: list[float], v2: list[float]) -> float:
        if not v1 or not v2 or len(v1) != len(v2):
            return 0.0
        dot = sum(a * b for a, b in zip(v1, v2))
        n1 = math.sqrt(sum(a * a for a in v1))
        n2 = math.sqrt(sum(b * b for b in v2))
        if n1 < 1e-9 or n2 < 1e-9:
            return 0.0
        return dot / (n1 * n2)

    @staticmethod
    def _extract_gguf_quant(parts: list[str]) -> Optional[str]:
        """GGUF dosya adından veya alt klasör adından quantization etiketini ayıklar."""
        quant_pattern = re.compile(
            r"(?:^|[-_.])((?:UD-)?(?:I?Q[1-8]_[A-Z0-9_]+|Q[458]_[01]|B?FP?16))(?:[-_.]|$)",
            re.IGNORECASE,
        )
        for seg in reversed(parts):
            cleaned = re.sub(r"\.gguf$", "", str(seg or "").strip(), flags=re.IGNORECASE)
            cleaned = re.sub(r"-\d{5}-of-\d{5}$", "", cleaned, flags=re.IGNORECASE)
            if not cleaned:
                continue
            m = quant_pattern.search(cleaned)
            if m:
                return m.group(1).upper()
        return None

    @classmethod
    def normalize_model_pull_reference(cls, raw_input: str) -> str:
        """HuggingFace bağlantısı, CLI komutu veya Ollama model adını geçerli yerel pull referansına dönüştürür."""
        raw = str(raw_input or "").strip().strip('"').strip("'")
        if not raw:
            raise ValueError("Model bağlantısı veya adı boş olamaz.")
        if any(ch in raw for ch in ("\r", "\n", ";", "&", "|", "`", "$", "<", ">")):
            raise ValueError("Model referansında geçersiz kontrol karakteri bulunuyor.")

        candidate = raw
        if any(ch.isspace() for ch in raw):
            try:
                tokens = shlex.split(raw)
            except ValueError:
                tokens = raw.split()
            extracted: Optional[str] = None
            for idx, tok in enumerate(tokens):
                low_tok = tok.lower()
                if low_tok in {"-hf", "--hf-repo", "--hf"} and idx + 1 < len(tokens):
                    hf_arg = tokens[idx + 1].strip().strip('"').strip("'")
                    if hf_arg and not hf_arg.startswith(("http://", "https://", "hf.co/", "huggingface.co/")):
                        hf_arg = f"hf.co/{hf_arg.lstrip('/')}"
                    extracted = hf_arg
                    break
            if extracted is None and tokens:
                first_cmd = Path(tokens[0]).name.lower()
                if first_cmd in {"ollama", "ollama.exe"}:
                    start_idx = 2 if (len(tokens) >= 2 and tokens[1].lower() in {"run", "pull", "create"}) else 1
                    for tok in tokens[start_idx:]:
                        if tok.startswith("-"):
                            continue
                        extracted = tok.strip().strip('"').strip("'")
                        break
            if extracted is None:
                for tok in tokens:
                    if "huggingface.co/" in tok.lower() or "hf.co/" in tok.lower():
                        extracted = tok.strip().strip('"').strip("'")
                        break
            if not extracted:
                raise ValueError("Yapıştırılan komut içinden geçerli bir model referansı ayrıştırılamadı.")
            candidate = extracted

        if "cloud" in candidate.lower():
            raise ValueError("Yerel model deposuna bulut (:cloud) modeli indirilemez.")

        low_cand = candidate.lower()
        if low_cand.startswith(("http://", "https://", "huggingface.co/", "www.huggingface.co/", "hf.co/")):
            url_str = candidate if "://" in candidate else f"https://{candidate}"
            parsed = urlparse(url_str)
            host = (parsed.hostname or "").lower()
            if host not in {"huggingface.co", "www.huggingface.co", "hf.co"}:
                raise ValueError("Yalnızca HuggingFace (huggingface.co / hf.co) bağlantıları desteklenir.")
            path_parts = [p for p in (parsed.path or "").split("/") if p]
            if len(path_parts) < 2:
                raise ValueError("HuggingFace bağlantısı en az 'kullanici/depo' biçiminde olmalıdır.")
            owner = path_parts[0]
            raw_repo = path_parts[1]
            tag: Optional[str] = None
            if ":" in raw_repo:
                repo, tag_part = raw_repo.split(":", 1)
                tag = tag_part.strip() or None
            else:
                repo = raw_repo
            if len(path_parts) >= 4 and path_parts[2].lower() in {"blob", "resolve"}:
                file_parts = path_parts[4:] if len(path_parts) >= 5 else [path_parts[3]]
                detected_quant = cls._extract_gguf_quant(file_parts)
                if detected_quant:
                    tag = detected_quant
            normalized = f"hf.co/{owner}/{repo}" + (f":{tag}" if tag else "")
        else:
            normalized = candidate.strip()
            if not re.fullmatch(r"[A-Za-z0-9._/@:-]+", normalized):
                raise ValueError("Geçersiz model referansı biçimi.")

        if "cloud" in normalized.lower():
            raise ValueError("Yerel model deposuna bulut (:cloud) modeli indirilemez.")
        return normalized


normalize_model_pull_reference = OllamaModel.normalize_model_pull_reference

