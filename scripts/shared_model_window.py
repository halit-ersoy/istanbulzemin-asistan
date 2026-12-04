"""Windows desktop window bundled with the local model worker."""

import ctypes
import json
import os
import platform
import queue
import ssl
import threading
import time
import tkinter as tk
import urllib.error
from ctypes import wintypes
from pathlib import Path
from tkinter import ttk

from shared_model_worker import local_models, request, run_job, server_origin


class _Blob(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _protect(data, *, decrypt=False):
    source = ctypes.create_string_buffer(data)
    blob = _Blob(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_ubyte)))
    result = _Blob()
    crypt = ctypes.windll.crypt32
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not operation(ctypes.byref(blob), None, None, None, None, 1, ctypes.byref(result)):
        raise OSError("Windows paylaşım bilgilerini koruyamadı.")
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(result.data, result.length)
    finally:
        free(result.data)


def _pairing_file():
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "Istanbulzemin" / "shared-model.dat" if base and os.name == "nt" else None


def load_pairing():
    path = _pairing_file()
    try:
        data = json.loads(_protect(path.read_bytes(), decrypt=True)) if path else None
        if isinstance(data, list) and len(data) == 4 and all(isinstance(item, str) for item in data):
            return tuple(data)
    except (OSError, ValueError):
        pass
    return None


def save_pairing(link):
    path = _pairing_file()
    if not path:
        return
    try:
        if link is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_protect(json.dumps(link).encode("utf-8")))
    except OSError:
        pass


def exchange(url, body, token=None):
    with request(url, body, token) as response:
        return json.load(response)


class SharingWindow:
    def __init__(self, root, server):
        self.root = root
        self.root.title("İstanbulzemin · Model Paylaş")
        self.root.minsize(435, 300)
        self.server = tk.StringVar(value=server)
        self.model = tk.StringVar()
        self.status = tk.StringVar(value="Ollama modelleri aranıyor…")
        self.code = tk.StringVar()
        self.updates = queue.SimpleQueue()
        self.stop = None
        self.link = load_pairing()
        if self.link and self.link[0] == server:
            self.model.set(self.link[1])
        panel = ttk.Frame(root, padding=22)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text="Yerel modeli paylaş", font=("Segoe UI", 17, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(panel, text="Sunucu (ör. http://Yakup.local)").grid(row=1, column=0, sticky="w", pady=(14, 2))
        ttk.Entry(panel, textvariable=self.server).grid(row=2, column=0, sticky="ew")
        ttk.Label(panel, text="Bilgisayarınızdaki model").grid(row=3, column=0, sticky="w", pady=(12, 2))
        self.choices = ttk.Combobox(panel, textvariable=self.model, state="readonly")
        self.choices.grid(row=4, column=0, sticky="ew")
        actions = ttk.Frame(panel)
        actions.grid(row=5, column=0, sticky="w", pady=12)
        self.share = ttk.Button(actions, text="Paylaş", command=self.start)
        self.share.pack(side="left")
        ttk.Button(actions, text="Modelleri yenile", command=self.load_models).pack(side="left", padx=6)
        self.cancel = ttk.Button(actions, text="Durdur", command=self.stop_sharing, state="disabled")
        self.cancel.pack(side="left")
        ttk.Label(panel, textvariable=self.status, wraplength=390).grid(row=6, column=0, sticky="w")
        self.code_row = ttk.Frame(panel)
        self.code_row.grid(row=7, column=0, sticky="w", pady=(12, 0))
        ttk.Label(self.code_row, textvariable=self.code, font=("Consolas", 19, "bold")).pack(side="left")
        ttk.Button(self.code_row, text="Kopyala", command=self.copy_code).pack(side="left", padx=10)
        self.code_row.grid_remove()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self.receive)
        self.load_models()

    def load_models(self):
        if self.stop is not None:
            return
        self.share.state(["disabled"])
        self.status.set("Ollama modelleri aranıyor…")

        def list_models():
            try:
                names = [name for name in local_models() if "embed" not in name.lower() and "cloud" not in name.lower()]
                self.updates.put(("models", names))
            except (OSError, ValueError):
                self.updates.put(("error", "Ollama açık değil veya yerel model listesi alınamadı."))

        threading.Thread(target=list_models, daemon=True).start()

    def start(self):
        model = self.model.get()
        try:
            origin = server_origin(self.server.get())
        except ValueError as exc:
            self.status.set(str(exc))
            return
        if not model or self.stop is not None:
            return
        self.stop = threading.Event()
        self.share.state(["disabled"])
        self.choices.state(["disabled"])
        self.cancel.state(["!disabled"])
        self.status.set("Sunucuya bağlanılıyor…")
        threading.Thread(target=self.share_model, args=(origin, model, self.stop), daemon=True).start()

    def pair(self, base, model, stop):
        offer = exchange(base + "/offers", {"label": platform.node()[:80] or "Windows", "model": model})
        code, token = offer["code"], offer["token"]
        self.updates.put(("code", code))
        cutoff = time.monotonic() + offer["expires_in"]
        try:
            while not stop.is_set() and time.monotonic() < cutoff:
                data = exchange(base + "/offers/status", {"code": code}, token)
                if data["share_id"]:
                    return data["share_id"], token
                stop.wait(2)
        finally:
            if stop.is_set():
                try:
                    exchange(base + "/offers/withdraw", {"code": code}, token)
                except OSError:
                    pass
        if not stop.is_set():
            raise LookupError("Eşleştirme süresi doldu. Yeniden Paylaş’a tıklayın.")
        return None

    def share_model(self, server, model, stop):
        base = server + "/api/models/shared"
        try:
            previous = self.link
            if previous and previous[:2] == (server, model):
                share_id, token = previous[2:]
                try:
                    first = exchange(f"{base}/{share_id}/poll", {"model": model}, token)
                except urllib.error.HTTPError as exc:
                    if exc.code != 401:
                        raise
                    previous = None
            else:
                previous = None
            if previous is None:
                paired = self.pair(base, model, stop)
                if not paired:
                    return
                share_id, token = paired
                first = exchange(f"{base}/{share_id}/poll", {"model": model}, token)
                self.link = (server, model, share_id, token)
                save_pairing(self.link)
            endpoint = f"{base}/{share_id}"
            self.updates.put(("connected", "Bağlandı · " + model))
            reply = first
            while not stop.is_set():
                if reply.get("job"):
                    run_job(endpoint, token, model, reply["job"], stop)
                if stop.wait(1.5):
                    break
                reply = exchange(endpoint + "/poll", {"model": model}, token)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                self.link = None
                save_pairing(None)
            messages = {401: "Bağlantı kaldırılmış. Yeniden Paylaş’a tıklayın.",
                        404: "Eşleştirme kodunun süresi doldu.",
                        429: "Çok sayıda kod açıldı. Birkaç dakika sonra yeniden deneyin."}
            self.updates.put(("status", messages.get(exc.code, "Sunucu bağlantıyı kabul etmedi.")))
        except LookupError as exc:
            self.updates.put(("status", str(exc)))
        except PermissionError as exc:
            self.updates.put(("status", str(exc)))
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                message = "Sunucu sertifikası doğrulanamadı. Yerel ağdaki sunucu için HTTP adresini kullanabilirsiniz."
            else:
                message = "Sunucuya ulaşılamadı. Adresi ve yerel ağ bağlantısını kontrol edin."
            self.updates.put(("status", message))
        except (OSError, ValueError):
            self.updates.put(("status", "Bağlantı kurulamadı. Sunucu adresini ve yerel ağı kontrol edin."))
        finally:
            self.updates.put(("stopped", None))

    def stop_sharing(self):
        if self.stop is not None:
            self.stop.set()
            self.status.set("Paylaşım durduruldu.")
            self.cancel.state(["disabled"])

    def copy_code(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.code.get())

    def receive(self):
        while not self.updates.empty():
            event, value = self.updates.get()
            if event == "models":
                self.choices["values"] = value
                self.model.set(self.model.get() if self.model.get() in value else (value[0] if value else ""))
                self.status.set("Paylaşacağınız modeli seçin." if value else "Paylaşılabilecek yerel model bulunamadı.")
                if value:
                    self.share.state(["!disabled"])
            elif event in {"error", "status"}:
                self.status.set(value)
            elif event == "code":
                self.code.set(value)
                self.status.set("Sunucuda Ayarlar → Model Paylaşımı bölümüne bu kodu girin. Kod 5 dakika geçerli.")
                self.code_row.grid()
            elif event in {"connected", "stopped"}:
                self.code.set("")
                self.code_row.grid_remove()
                if event == "connected":
                    self.status.set(value)
                else:
                    self.stop = None
                    self.choices.configure(state="readonly")
                    self.share.state(["!disabled"])
                    self.cancel.state(["disabled"])
        self.root.after(100, self.receive)

    def close(self):
        self.stop_sharing()
        self.root.destroy()


def main(server):
    root = tk.Tk()
    SharingWindow(root, server)
    root.mainloop()
