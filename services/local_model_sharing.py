"""Run one workstation share inside the Asistan process."""

from __future__ import annotations

import json
import os
import socket
import ssl
import threading
import time
from urllib.error import HTTPError, URLError

from services.shared_model_service import MODEL_NAME
from views.static import shared_model_worker as worker


def sharing_server() -> str:
    return worker.server_origin(os.getenv("ISTANBULZEMIN_SHARED_MODEL_SERVER_URL") or "http://Yakup.local")


def available_models() -> list[str]:
    return sorted({
        name for name in worker.local_models()
        if MODEL_NAME.fullmatch(name) and "cloud" not in name.lower() and "embed" not in name.lower()
    }, key=str.casefold)


def _exchange(url, body, token=None):
    with worker.request(url, body, token, timeout=6) as response:
        return json.load(response)


class LocalModelSharing:
    def __init__(self):
        self._lock = threading.Lock()
        self._stop = None
        self._state = {"state": "idle"}

    def status(self):
        with self._lock:
            return dict(self._state)

    def _set_state(self, state, **fields):
        with self._lock:
            if not self._stop.is_set():
                self._state = {"state": state, **fields}

    def start(self, model):
        server = sharing_server()
        with self._lock:
            if self._stop is not None:
                raise RuntimeError("Önce mevcut paylaşımı durdurun.")
            stop = threading.Event()
            self._state = {"state": "starting", "model": model}
            self._stop = stop
            threading.Thread(target=self._run, args=(server, model, stop), daemon=True).start()
            return dict(self._state)

    def stop(self):
        with self._lock:
            if self._stop is not None:
                self._stop.set()
                self._state = {"state": "stopping"}
            return dict(self._state)

    def _run(self, server, model, stop):
        base = server + "/api/models/shared"
        offer = None
        endpoint = None
        error = None
        try:
            try:
                models = available_models()
            except (OSError, ValueError) as exc:
                raise LookupError("Bu bilgisayarda Ollama'ya ulaşılamadı.") from exc
            if model not in models:
                raise LookupError("Seçtiğiniz Ollama modeli bu bilgisayarda kurulu değil.")
            if stop.is_set():
                return
            offer = _exchange(base + "/offers", {"model": model, "label": socket.gethostname()[:80]})
            code, token = offer["code"], offer["token"]
            deadline = time.monotonic() + offer["expires_in"]
            self._set_state("waiting", model=model, code=code, server=server)
            while not stop.is_set() and time.monotonic() < deadline:
                share_id = _exchange(base + "/offers/status", {"code": code}, token)["share_id"]
                if share_id:
                    endpoint = f"{base}/{share_id}"
                    self._serve(endpoint, token, model, stop)
                    return
                stop.wait(1)
            if not stop.is_set():
                error = "Kodun süresi doldu. Yeni kod için yeniden Paylaş’a tıklayın."
        except HTTPError as exc:
            error = {
                401: "Model bağlantısı sunucudan kaldırıldı. Yeniden Paylaş’a tıklayın.",
                403: "Sunucu bu bağlantıyı kabul etmedi. Asistan’ı ve sunucuyu aynı yerel ağdan açın.",
                404: "Kodun süresi doldu veya sunucu yeniden başlatıldı. Yeniden Paylaş’a tıklayın.",
                429: "Çok sayıda kod açıldı. Birkaç dakika sonra yeniden deneyin.",
            }.get(exc.code, f"Sunucu paylaşım isteğini tamamlayamadı (HTTP {exc.code}).")
        except URLError as exc:
            error = ("Sunucunun HTTPS sertifikası doğrulanamadı."
                     if isinstance(exc.reason, ssl.SSLCertVerificationError)
                     else f"{server} adresine ulaşılamadı. Asistan ve sunucu aynı yerel ağda olmalı.")
        except (LookupError, PermissionError) as exc:
            error = str(exc)
        except (OSError, ValueError, KeyError, TypeError):
            error = f"{server} ile paylaşım bağlantısı kurulamadı."
        finally:
            if offer:
                try:
                    if endpoint:
                        _exchange(endpoint + "/disconnect", {}, offer["token"])
                    else:
                        _exchange(base + "/offers/withdraw", {"code": offer["code"], "disconnect": True}, offer["token"])
                except (OSError, ValueError):
                    pass
            with self._lock:
                self._state = {"state": "error", "message": error} if error and not stop.is_set() else {"state": "idle"}
                self._stop = None

    def _serve(self, endpoint, token, model, stop):
        while not stop.is_set():
            try:
                job = _exchange(endpoint + "/poll", {"model": model}, token).get("job")
                self._set_state("connected", model=model)
                if job:
                    worker.run_job(endpoint, token, model, job, stop)
            except OSError as exc:
                if isinstance(exc, HTTPError) and 400 <= exc.code < 500 and exc.code != 429:
                    raise
                self._set_state("reconnecting", model=model)
                stop.wait(4)
                continue
            stop.wait(1)
