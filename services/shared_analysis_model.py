"""Structured generation for the deep-analysis queue via a paired workstation."""

import hashlib
from contextlib import closing, contextmanager
from typing import Any, Callable

from models.ollama_model import LocalModelCancelled, LocalModelUnavailable
from models.provider_model import ProviderModel


class SharedAnalysisModel:
    def __init__(self, shares):
        self.shares = shares
        self.llm_model = ""
        self.label = ""
        self.deep_think_enabled = False
        self._stop_check = lambda: False
        self._progress = None
        self.last_generation_metrics: dict[str, Any] = {}

    def require_online(self, choice: str | None = None) -> dict[str, Any]:
        target = self.llm_model if choice is None else choice
        for model in self.shares.list_models():
            if model["choice"] == target and model["online"]:
                return model
        raise LocalModelUnavailable("Derin analiz için bağlı bir paylaşılan model seçin.")

    def get_model_digest(self, model_name: str | None = None) -> str:
        model = self.require_online(model_name)
        # Pair identity isolates artifacts from different workstations. The
        # sharing protocol does not report a worker-side model-file digest.
        return hashlib.sha256(f'{model["choice"]}:{model["model"]}'.encode()).hexdigest()

    @contextmanager
    def bind_stop_check(self, check: Callable[[], bool]):
        previous = self._stop_check
        self._stop_check = check
        try:
            yield
        finally:
            self._stop_check = previous

    @contextmanager
    def bind_stream_progress(self, callback):
        previous = self._progress
        self._progress = callback
        try:
            yield
        finally:
            self._progress = previous

    def is_set(self) -> bool:
        return self._stop_check()

    def generate_structured_json(self, prompt, json_schema, fallback_data=None, min_predict=0):
        self.require_online()
        parts = []
        generated_chars = 0
        thinking_chars = 0
        chunks = 0
        if self._progress is not None:
            self._progress({"stream_phase": "waiting_first_token"})
        self.last_generation_metrics = {}
        stream = self.shares.stream(
            self.llm_model, prompt, think=self.deep_think_enabled,
            cancel_event=self, json_schema=json_schema, min_predict=min_predict,
        )
        with closing(stream):
            for event in stream:
                kind = event["type"]
                if kind == "cancelled":
                    raise LocalModelCancelled(event["message"])
                if kind == "error":
                    if event.get("unavailable"):
                        raise LocalModelUnavailable(event["message"])
                    raise RuntimeError(event["message"])
                if kind == "token":
                    parts.append(event["delta"])
                    generated_chars += len(event["delta"])
                elif kind == "thinking":
                    thinking_chars += len(event["delta"])
                if self._progress is not None and kind in ("token", "thinking"):
                    chunks += 1
                    self._progress({
                        "stream_phase": "generating" if kind == "token" else "thinking",
                        "response_chars": generated_chars,
                        "thinking_chars": thinking_chars,
                        "chunk_count": chunks,
                    })
        result = ProviderModel._extract_json_object("".join(parts))
        if result is None:
            raise ValueError("Paylaşılan model geçerli JSON üretmedi.")
        return result
