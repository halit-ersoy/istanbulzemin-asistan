
"""Fixed cloud model catalog and streaming adapters for text generation."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class Endpoint:
    label: str
    env_key: str
    url: str
    protocol: str = "chat"


ENDPOINTS = {
    "openai": Endpoint("OpenAI", "OPENAI_API_KEY", "https://api.openai.com/v1/responses", "responses"),
    "anthropic": Endpoint("Anthropic", "ANTHROPIC_API_KEY", "https://api.anthropic.com/v1/messages", "anthropic"),
    "deepseek": Endpoint("DeepSeek", "DEEPSEEK_API_KEY", "https://api.deepseek.com/chat/completions"),
    "mistral": Endpoint("Mistral", "MISTRAL_API_KEY", "https://api.mistral.ai/v1/chat/completions"),
    "qwen": Endpoint("Alibaba Cloud", "DASHSCOPE_API_KEY", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions"),
    "xai": Endpoint("xAI", "XAI_API_KEY", "https://api.x.ai/v1/chat/completions"),
    "groq": Endpoint("Groq", "GROQ_API_KEY", "https://api.groq.com/openai/v1/chat/completions"),
}

# IDs are stable application choices. Model IDs and destinations are server-controlled.
MODELS = {
    "api:gpt-6-luna": ("openai", "gpt-6-luna", "GPT-6 Luna"),
    "api:gpt-6.2-sol": ("openai", "gpt-6.2-sol", "GPT-6.2 Sol"),
    "api:qwen3.8-flash": ("qwen", "qwen3.8-flash", "Qwen3.8 Flash"),
    "api:deepseek-flash": ("deepseek", "deepseek-flash", "DeepSeek Flash"),
    "api:mistral-small-2603": ("mistral", "mistral-small-2603", "Mistral Small 4"),
    "api:claude-sonnet-5-5": ("anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5"),
    "api:grok-4.3": ("xai", "grok-4.3", "Grok 4.3"),
    "api:groq-gpt-oss-120b": ("groq", "openai/gpt-oss-120b", "GPT-OSS 120B"),
}


def qwen_workspace_url(workspace: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", workspace):
        raise ValueError("Alibaba Cloud çalışma alanı kimliği yalnızca küçük harf, rakam ve tire içerebilir.")
    return f"https://{workspace}.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions"


def _request(endpoint, provider, model, key, prompt, max_tokens):
    payload = {"model": model, "stream": True}
    headers = {"Authorization": f"Bearer {key}"}
    if endpoint.protocol == "responses":
        payload.update(input=prompt, store=False, max_output_tokens=max_tokens)
    else:
        payload.update(messages=[{"role": "user", "content": prompt}], max_tokens=max_tokens)
    if endpoint.protocol == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if provider == "deepseek":
        payload["thinking"] = {"type": "disabled"}
    if provider == "qwen":
        payload["enable_thinking"] = False
    return headers, payload


def _event(protocol, data):
    kind = data.get("type")
    if data.get("error"):
        return "", "error", "error"
    if kind == "response.incomplete":
        return "", "error", "length"
    if kind == "response.refusal.delta":
        return "", "error", "refusal"
    if kind in {"error", "response.failed"}:
        return "", "error", "error"
    if protocol == "responses":
        if kind == "response.output_text.delta":
            return data.get("delta") or "", "", ""
        return "", ("done" if kind == "response.completed" else ""), ""
    if protocol == "anthropic":
        delta = data.get("delta") or {}
        if kind == "content_block_delta" and delta.get("type") == "text_delta":
            return delta.get("text") or "", "", ""
        if kind == "message_delta":
            stop_reason = delta.get("stop_reason")
            if stop_reason == "max_tokens":
                return "", "error", "length"
            if stop_reason == "refusal":
                return "", "error", "refusal"
        return "", ("done" if kind == "message_stop" else ""), ""
    choices = data.get("choices") or []
    if not choices:
        return "", "", ""
    choice = choices[0]
    reason = choice.get("finish_reason")
    text = (choice.get("delta") or {}).get("content") or ""
    if isinstance(text, list):
        text = "".join(part.get("text", "") for part in text if isinstance(part, dict) and part.get("type") == "text")
    if reason == "length":
        return text, "error", "length"
    if reason == "content_filter":
        return text, "error", "content_filter"
    return text, ("done" if reason == "stop" else ""), ""


def stream_text(choice, prompt, key, *, workspace="", deadline=None, cancel_event=None, max_tokens=8192):
    provider, model, title = MODELS[choice]
    endpoint = ENDPOINTS[provider]
    url = qwen_workspace_url(workspace) if provider == "qwen" and workspace else endpoint.url
    headers, payload = _request(endpoint, provider, model, key, prompt, max_tokens)
    end = deadline if deadline is not None else time.monotonic() + 180

    def stop_event():
        if cancel_event is not None and cancel_event.is_set():
            return {"type": "cancelled", "message": "Bulut model isteği durduruldu."}
        if time.monotonic() >= end:
            return {"type": "error", "truncated": False, "retryable": True, "message": f"{title} zamanında yanıt vermedi."}
        return None

    stopped = stop_event()
    if stopped:
        yield stopped
        return

    def _can_retry_pre_token(attempt_idx: int, sent_any: bool) -> bool:
        if attempt_idx > 0 or sent_any:
            return False
        if cancel_event is not None and cancel_event.is_set():
            return False
        return (end - time.monotonic()) > 6.0

    def _sleep_retry() -> bool:
        delay = min(0.35, max(0.05, end - time.monotonic() - 4.0))
        if cancel_event is not None:
            return not cancel_event.wait(delay)
        time.sleep(delay)
        return True

    termination_reason = ""
    last_http_status: int | None = None
    for attempt in range(2):
        timeout = min(45.0, max(0.1, end - time.monotonic()))
        sent = False
        termination_reason = ""
        last_http_status = None
        should_retry = False
        try:
            with httpx.stream("POST", url, headers=headers, json=payload, timeout=httpx.Timeout(timeout, connect=min(timeout, 8)), follow_redirects=False) as response:
                stream_done = threading.Event()
                cancel_watcher: threading.Thread | None = None
                if cancel_event is not None:
                    def _watch_cancel() -> None:
                        while not stream_done.is_set():
                            if cancel_event.wait(0.1):
                                close_fn = getattr(response, "close", None)
                                if callable(close_fn):
                                    try:
                                        close_fn()
                                    except Exception:
                                        pass
                                return

                    cancel_watcher = threading.Thread(
                        target=_watch_cancel,
                        name="iz-cloud-cancel-watch",
                        daemon=True,
                    )
                    cancel_watcher.start()
                try:
                    if not 200 <= response.status_code < 300:
                        last_http_status = int(response.status_code)
                        if response.status_code in {429, 500, 502, 503, 504} and _can_retry_pre_token(attempt, sent):
                            should_retry = True
                        else:
                            yield {
                                "type": "error",
                                "truncated": False,
                                "retryable": response.status_code in {429, 500, 502, 503, 504},
                                "message": f"{title} API isteğini tamamlayamadı (HTTP {response.status_code}).",
                            }
                            return
                    else:
                        for line in response.iter_lines():
                            stopped = stop_event()
                            if stopped:
                                yield stopped
                                return
                            if not line.startswith("data:"):
                                continue
                            raw = line[5:].strip()
                            if raw == "[DONE]":
                                if sent:
                                    return
                                break
                            text, status, reason = _event(endpoint.protocol, json.loads(raw))
                            if text:
                                sent = True
                                yield {"type": "token", "delta": text}
                            if reason:
                                termination_reason = reason
                            if status == "error":
                                break
                            if status == "done" and sent:
                                return
                            if status == "done":
                                break
                        stopped = stop_event()
                        if stopped:
                            yield stopped
                            return
                finally:
                    stream_done.set()
                    if cancel_watcher is not None:
                        cancel_watcher.join(timeout=0.5)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError, TypeError, AttributeError, IndexError):
            stopped = stop_event()
            if stopped:
                yield stopped
                return
            if _can_retry_pre_token(attempt, sent):
                should_retry = True
        if should_retry:
            if not _sleep_retry():
                yield {"type": "cancelled", "message": "Bulut model isteği durduruldu."}
                return
            continue
        break

    if termination_reason == "length":
        yield {
            "type": "error",
            "truncated": True,
            "retryable": True,
            "finish_reason": "length",
            "message": f"{title} yanıtı uzunluk sınırında kesildi.",
        }
        return
    if termination_reason in {"content_filter", "refusal"}:
        yield {
            "type": "error",
            "truncated": False,
            "retryable": False,
            "finish_reason": termination_reason,
            "message": f"{title} güvenlik/içerik politikası nedeniyle yanıtı durdurdu.",
        }
        return
    yield {
        "type": "error",
        "truncated": False,
        "retryable": last_http_status is None or last_http_status in {429, 500, 502, 503, 504},
        "message": f"{title} tamamlanmış bir yanıt döndürmedi.",
    }
