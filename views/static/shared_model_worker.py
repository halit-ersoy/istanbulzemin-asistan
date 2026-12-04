"""Run on the Windows workstation that owns the Ollama model. Python 3.10+."""

import argparse
import getpass
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


CLIENT = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
OLLAMA_URL = "http://127.0.0.1:11434"


def request(url, payload=None, token=None, timeout=10):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None if payload is None else json.dumps(payload).encode()
    return CLIENT.open(urllib.request.Request(url, data=body, headers=headers), timeout=timeout)


def local_models():
    with request(f"{OLLAMA_URL}/api/tags") as response:
        models = json.load(response).get("models") or []
    return [str(item.get("name") or item.get("model")) for item in models if item.get("name") or item.get("model")]


def installed(model):
    return model in local_models()


def run_job(endpoint, token, model, job, stop_event=None):
    stopped = threading.Event()
    finished = threading.Event()

    def stopping():
        return stopped.is_set() or (stop_event is not None and stop_event.is_set())

    def report(events, complete=False):
        payload = {"job_id": job["id"], "events": events, "finished": complete}
        with request(f"{endpoint}/report", payload, token) as reply:
            accepted = json.load(reply)["accepted"]
        if not accepted:
            stopped.set()

    def keepalive():
        while not finished.wait(4):
            try:
                report([])
            except OSError:
                stopped.set()
            if stopping():
                return

    monitor = threading.Thread(target=keepalive, daemon=True)
    monitor.start()
    batch = []
    last_send = time.monotonic()
    complete = False
    try:
        payload = {
            "model": model, "prompt": job["prompt"], "stream": True,
            "think": bool(job.get("think")),
            "options": {"num_ctx": 32768, "num_predict": 3072},
        }
        with request(f"{OLLAMA_URL}/api/generate", payload, timeout=85) as stream:
            for line in stream:
                if stopping():
                    return
                item = json.loads(line)
                if item.get("error"):
                    break
                for key, kind in (("thinking", "thinking"), ("response", "token")):
                    delta = item.get(key) or ""
                    for offset in range(0, len(delta), 8000):
                        batch.append({"type": kind, "delta": delta[offset:offset + 8000]})
                        if len(batch) == 40:
                            report(batch)
                            batch.clear()
                            last_send = time.monotonic()
                if batch and time.monotonic() - last_send > 0.24:
                    report(batch)
                    batch.clear()
                    last_send = time.monotonic()
                if item.get("done"):
                    complete = item.get("done_reason") != "length"
                    break
    except (OSError, ValueError):
        pass
    finally:
        finished.set()
    if not stopping():
        if not complete:
            batch.append({"type": "error", "message": "Bilgisayardaki Ollama yanıtı tamamlayamadı."})
        report(batch, complete=True)


def main():
    parser = argparse.ArgumentParser(description="Ollama modelini İstanbulzemin sunucusuna bağla.")
    parser.add_argument("--server", required=True)
    parser.add_argument("--share-id", required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    server = urlsplit(args.server)
    if (
        server.scheme != "https" or not server.hostname or server.username or server.password
        or server.path not in {"", "/"} or server.query or server.fragment
        or not re.fullmatch(r"[0-9a-f]{32}", args.share_id)
    ):
        parser.error("HTTPS sunucu adresi ve geçerli paylaşım kimliği gerekiyor.")
    token = getpass.getpass("Paylaşım anahtarı: ").strip()
    if not token:
        parser.error("Paylaşım anahtarı boş.")
    endpoint = f"https://{server.netloc}/api/models/shared/{args.share_id}"
    try:
        if not installed(args.model):
            parser.error("Model bu bilgisayarda kurulu değil. Ollama model adını ollama list ile kontrol edin.")
    except (OSError, ValueError):
        parser.error("Bu bilgisayardaki Ollama servisine ulaşılamadı.")
    print("Model paylaşımı başlatıldı. Durdurmak için Ctrl+C.")
    while True:
        try:
            with request(f"{endpoint}/poll", {"model": args.model}, token) as response:
                job = json.load(response).get("job")
            if job:
                run_job(endpoint, token, args.model, job)
            else:
                time.sleep(2)
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403, 409}:
                parser.error("Sunucu paylaşımı reddetti. Adresi, model adını ve paylaşım anahtarını kontrol edin.")
            time.sleep(4)
        except (OSError, ValueError):
            print("Bağlantı kesildi. Sunucu ve HTTPS sertifikası kontrol ediliyor…")
            time.sleep(5)


if __name__ == "__main__":
    for terminal in (sys.stdout, sys.stderr):
        if hasattr(terminal, "reconfigure"):
            terminal.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except KeyboardInterrupt:
        print("\nModel paylaşımı durduruldu.")
