"""Run on the Windows workstation that owns the Ollama model. Python 3.10+."""

import argparse
import getpass
import ipaddress
import json
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


CLIENT = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
OLLAMA_URL = "http://127.0.0.1:11434"
PRIVATE_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))


def server_origin(value):
    try:
        parsed = urlsplit(value.strip())
        if (
            parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None
            and parsed.password is None and parsed.path in {"", "/"} and not parsed.query
            and not parsed.fragment and (parsed.port is None or 0 < parsed.port <= 65535)
        ):
            return f"{parsed.scheme}://{parsed.netloc}"
    except ValueError:
        pass
    raise ValueError("Sunucu adresini http://sunucu.local veya https://sunucu biçiminde yazın.")


def _pin_lan_http(url):
    parsed = urlsplit(url)
    port = parsed.port or 80
    addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    approved = []
    for result in addresses:
        address = ipaddress.ip_address(result[4][0].split("%", 1)[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if address.is_loopback or any(address in network for network in PRIVATE_NETWORKS):
            approved.append(address)
    if not approved:
        raise PermissionError("HTTP paylaşımı yalnız yerel ağ adresleriyle çalışır.")
    address = min(approved, key=lambda value: value.version)
    authority = f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"
    return urlunsplit(parsed._replace(netloc=authority)), parsed.netloc


def request(url, payload=None, token=None, timeout=10):
    headers = {"Content-Type": "application/json"}
    if urlsplit(url).scheme == "http":
        url, headers["Host"] = _pin_lan_http(url)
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
    trunc_reason = ""
    try:
        payload = {
            "model": model, "prompt": job["prompt"], "stream": True,
            "think": bool(job.get("think")),
            "options": {"num_ctx": 32768, "num_predict": 8192 if job.get("think") else 4096},
        }
        if isinstance(job.get("json_schema"), dict):
            payload["format"] = job["json_schema"]
            payload["options"]["num_predict"] = max(8192 if payload["think"] else 4096, int(job.get("min_predict") or 0))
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
                    trunc_reason = str(item.get("done_reason") or "").strip().lower()
                    complete = trunc_reason != "length"
                    break
    except (OSError, ValueError):
        pass
    finally:
        finished.set()
    if not stopping():
        if not complete:
            batch.append({
                "type": "error",
                "truncated": trunc_reason == "length",
                "retryable": True,
                "message": (
                    "Bilgisayardaki Ollama yanıtı uzunluk sınırında kesildi."
                    if trunc_reason == "length"
                    else "Bilgisayardaki Ollama yanıtı tamamlayamadı."
                ),
            })
        report(batch, complete=True)


def main():
    parser = argparse.ArgumentParser(description="Ollama modelini İstanbulzemin sunucusuna bağla.")
    parser.add_argument("--server", required=True)
    parser.add_argument("--share-id", required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    try:
        server = server_origin(args.server)
    except ValueError as exc:
        parser.error(str(exc))
    if not re.fullmatch(r"[0-9a-f]{32}", args.share_id):
        parser.error("Geçerli paylaşım kimliği gerekiyor.")
    token = getpass.getpass("Paylaşım anahtarı: ").strip()
    if not token:
        parser.error("Paylaşım anahtarı boş.")
    endpoint = f"{server}/api/models/shared/{args.share_id}"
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
            print("Bağlantı kesildi. Sunucu adresi ve yerel ağ kontrol ediliyor…")
            time.sleep(5)


if __name__ == "__main__":
    for terminal in (sys.stdout, sys.stderr):
        if hasattr(terminal, "reconfigure"):
            terminal.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except KeyboardInterrupt:
        print("\nModel paylaşımı durduruldu.")
