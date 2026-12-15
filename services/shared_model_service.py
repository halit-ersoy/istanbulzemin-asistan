"""Pair a trusted LAN workstation with the server for response generation."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any


MODEL_PREFIX = "shared:"
HEARTBEAT_SECONDS = 18
OFFER_SECONDS = 300
MAX_PROMPT_CHARS = 160_000
MAX_OUTPUT_CHARS = 80_000
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class _Job:
    id: str
    prompt: str
    deadline: float
    think: bool
    json_schema: dict[str, Any] | None = None
    min_predict: int = 0
    background: bool = False
    claimed: bool = False
    finished: bool = False
    cancelled: bool = False
    size: int = 0
    events: deque[dict[str, Any]] = field(default_factory=deque)


@dataclass
class _Offer:
    id: str
    label: str
    model: str
    digest: str
    peer: str
    deadline: float
    claimed: bool = False


class SharedModelService:
    def __init__(self, catalog):
        self.catalog = catalog
        self._changed = threading.Condition()
        self._seen: dict[str, float] = {}
        self._jobs: dict[str, _Job] = {}
        self._offers: dict[str, _Offer] = {}
        with catalog.atomic("shared_model_schema"):
            catalog._conn.execute("""
                CREATE TABLE IF NOT EXISTS shared_models (
                    id TEXT PRIMARY KEY, label TEXT NOT NULL, model TEXT NOT NULL,
                    secret_digest TEXT NOT NULL
                )
            """)

    def list_models(self):
        rows = self.catalog._conn.execute(
            "SELECT id, label, model FROM shared_models ORDER BY label, id"
        ).fetchall()
        with self._changed:
            now = time.monotonic()
            return [
                {**dict(row), "choice": MODEL_PREFIX + row["id"],
                 "online": now - self._seen.get(row["id"], float("-inf")) <= HEARTBEAT_SECONDS}
                for row in rows
            ]

    def register(self, label: str, model: str):
        label, model = label.strip(), model.strip()
        if not label or not MODEL_NAME.fullmatch(model) or "cloud" in model.lower():
            raise ValueError("Bir ad ve yerel Ollama modelinin tam adını yazın.")
        share_id, secret = uuid.uuid4().hex, secrets.token_urlsafe(32)
        with self.catalog.atomic("shared_model_register"):
            self.catalog._conn.execute(
                "INSERT INTO shared_models (id, label, model, secret_digest) VALUES (?, ?, ?, ?)",
                (share_id, label, model, _digest(secret)),
            )
        return {"id": share_id, "label": label, "model": model, "token": secret}

    def _prune_offers(self):
        now = time.monotonic()
        self._offers = {code: offer for code, offer in self._offers.items() if offer.deadline > now}

    def offer(self, label: str, model: str, peer: str):
        label, model = label.strip(), model.strip()
        if not label or not MODEL_NAME.fullmatch(model) or "cloud" in model.lower():
            raise ValueError("Geçerli bir yerel Ollama modeli seçin.")
        code, token = secrets.token_hex(6).upper(), secrets.token_urlsafe(32)
        with self._changed:
            self._prune_offers()
            if len(self._offers) >= 128 or sum(o.peer == peer for o in self._offers.values()) >= 6:
                raise OverflowError("Bu bilgisayardan çok sayıda eşleştirme açıldı. Birkaç dakika sonra deneyin.")
            while code in self._offers:
                code = secrets.token_hex(6).upper()
            self._offers[code] = _Offer(
                uuid.uuid4().hex, label, model, _digest(token), peer, time.monotonic() + OFFER_SECONDS,
            )
        return {"code": "-".join(code[i:i + 4] for i in range(0, 12, 4)),
                "token": token, "expires_in": OFFER_SECONDS}

    def claim_offer(self, code: str):
        normalized = code.strip().replace("-", "").upper()
        with self._changed:
            self._prune_offers()
            offer = self._offers.get(normalized)
            if not offer or offer.claimed:
                raise LookupError("Eşleştirme kodu geçersiz, kullanılmış veya süresi dolmuş.")
            with self.catalog.atomic("shared_model_claim"):
                self.catalog._conn.execute(
                    "INSERT INTO shared_models (id, label, model, secret_digest) VALUES (?, ?, ?, ?)",
                    (offer.id, offer.label, offer.model, offer.digest),
                )
            offer.claimed = True
            return {"id": offer.id, "label": offer.label, "model": offer.model}

    def offer_status(self, code: str, token: str):
        with self._changed:
            self._prune_offers()
            offer = self._offers.get(code.strip().replace("-", "").upper())
            if not offer:
                raise LookupError("Eşleştirme kodunun süresi doldu.")
            if not token or not hmac.compare_digest(offer.digest, _digest(token)):
                raise PermissionError("Paylaşım anahtarı geçersiz.")
            return {"share_id": offer.id if offer.claimed else None}

    def withdraw_offer(self, code: str, token: str, *, disconnect: bool = False):
        normalized = code.strip().replace("-", "").upper()
        with self._changed:
            self._prune_offers()
            offer = self._offers.get(normalized)
            if offer and not hmac.compare_digest(offer.digest, _digest(token)):
                raise PermissionError("Paylaşım anahtarı geçersiz.")
            if offer and (not offer.claimed or disconnect):
                if offer.claimed:
                    self.revoke(offer.id)
                self._offers.pop(normalized)

    def disconnect(self, share_id: str, token: str):
        with self._changed:
            self._check_worker(share_id, token)
            self.revoke(share_id)

    def revoke(self, share_id: str):
        with self._changed:
            with self.catalog.atomic("shared_model_revoke"):
                self.catalog._conn.execute("DELETE FROM shared_models WHERE id = ?", (share_id,))
            self._seen.pop(share_id, None)
            job = self._jobs.get(share_id)
            if job and not job.finished:
                job.events.append({"type": "error", "message": "Paylaşılan modelin bağlantısı kaldırıldı.", "unavailable": True})
                job.finished = True
            self._changed.notify_all()

    def _check_worker(self, share_id: str, token: str):
        row = self.catalog._conn.execute(
            "SELECT model, secret_digest FROM shared_models WHERE id = ?", (share_id,)
        ).fetchone()
        if not row or not token or not hmac.compare_digest(row["secret_digest"], _digest(token)):
            raise PermissionError("Paylaşım anahtarı geçersiz.")
        return str(row["model"])

    def poll(self, share_id: str, token: str, worker_model: str):
        with self._changed:
            configured = self._check_worker(share_id, token)
            if worker_model != configured:
                raise ValueError("Bilgisayardaki model adı sunucuda tanımlanan adla eşleşmiyor.")
            self._seen[share_id] = time.monotonic()
            job = self._jobs.get(share_id)
            if not job or job.claimed or job.finished or job.deadline <= time.monotonic():
                return None
            job.claimed = True
            payload = {"id": job.id, "prompt": job.prompt, "think": job.think}
            if job.json_schema is not None:
                payload.update(json_schema=job.json_schema, min_predict=job.min_predict)
            return payload

    def publish(self, share_id: str, token: str, job_id: str, events: list[dict[str, Any]], finished: bool):
        with self._changed:
            self._check_worker(share_id, token)
            job = self._jobs.get(share_id)
            if not job or job.id != job_id or not job.claimed or job.finished or job.cancelled or job.deadline <= time.monotonic():
                return False
            self._seen[share_id] = time.monotonic()
            for event in events:
                delta = str(event.get("delta") or "")
                job.size += len(delta)
                if job.size > MAX_OUTPUT_CHARS:
                    job.events.append({"type": "error", "truncated": True, "message": "Paylaşılan model çıktı sınırına ulaştı."})
                    finished = True
                    break
                if event["type"] == "error":
                    err_ev = {"type": "error", "message": str(event.get("message") or "Yerel model hata verdi.")[:300]}
                    if event.get("truncated"):
                        err_ev["truncated"] = True
                    if event.get("retryable"):
                        err_ev["retryable"] = True
                    job.events.append(err_ev)
                    finished = True
                    break
                if delta:
                    job.events.append({"type": event["type"], "delta": delta})
            job.finished = finished
            self._changed.notify_all()
            return True

    def stream(self, choice, prompt, *, think=False, cancel_event=None, deadline=None, json_schema=None, min_predict=0, background=False):
        share_id = choice.removeprefix(MODEL_PREFIX)
        now = time.monotonic()
        if len(prompt) > MAX_PROMPT_CHARS:
            yield {"type": "error", "message": "İstem paylaşılan modelin boyut sınırını aşıyor."}
            return
        job = _Job(
            uuid.uuid4().hex, prompt, min(deadline or now + 180, now + 180),
            bool(think), json_schema, min_predict, background=background,
        )
        with self._changed:
            current = self._jobs.get(share_id)
            if now - self._seen.get(share_id, float("-inf")) > HEARTBEAT_SECONDS:
                failure = "Paylaşılan model çevrimdışı. Bilgisayardaki bağlantıyı açın veya başka model seçin."
            elif current and not current.cancelled and not (current.background and not background):
                failure = "Paylaşılan model başka bir yanıt hazırlıyor."
            else:
                failure = None
                self._jobs[share_id] = job
                self._changed.notify_all()
        if failure:
            yield {"type": "error", "message": failure, "unavailable": True}
            return
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    with self._changed:
                        job.cancelled = True
                        job.finished = True
                        if self._jobs.get(share_id) is job:
                            self._jobs.pop(share_id, None)
                        self._changed.notify_all()
                    yield {"type": "cancelled", "message": "Paylaşılan model isteği durduruldu."}
                    return
                with self._changed:
                    if self._jobs.get(share_id) is not job:
                        event = {"type": "error", "message": "Yeni yanıt isteği arka plan işleminin yerini aldı."}
                    elif time.monotonic() >= job.deadline:
                        event = {"type": "error", "message": "Paylaşılan model zamanında yanıt vermedi."}
                    elif job.events:
                        event = job.events.popleft()
                    elif job.finished:
                        return
                    elif time.monotonic() - self._seen.get(share_id, float("-inf")) > HEARTBEAT_SECONDS:
                        event = {"type": "error", "message": "Paylaşılan model bağlantısı kesildi.", "unavailable": True}
                    else:
                        self._changed.wait(timeout=0.15)
                        continue
                yield event
                if event["type"] == "error":
                    return
        finally:
            with self._changed:
                if self._jobs.get(share_id) is job:
                    self._jobs.pop(share_id, None)
