"""Sistem donanım taraması ve işlem bazlı CPU/GPU hesaplama birimi yöneticisi."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import threading
from typing import Any, Optional

import httpx

from models.settings_model import PROJECT_ROOT
from services.vector_store_service import VectorStoreService, _is_safe_qdrant_url

_VALID_DEVICES = {"auto", "cpu", "gpu"}
_VALID_PDF_BACKENDS = {"auto", "native", "docling"}
_VALID_QDRANT_MODES = {"embedded_cpu", "server_cpu"}


@dataclass
class ComputePreferences:
    ocr_device: str = "auto"
    ocr_threads: int = 0
    pdf_backend: str = "auto"
    embedding_device: str = "auto"
    deep_analysis_device: str = "auto"
    chat_device: str = "auto"
    qdrant_mode: str = "embedded_cpu"
    qdrant_url: str = ""

    def normalized(self) -> "ComputePreferences":
        ocr_dev = str(self.ocr_device or "auto").strip().lower()
        if ocr_dev == "cuda":
            ocr_dev = "gpu"
        if ocr_dev not in _VALID_DEVICES:
            ocr_dev = "auto"

        emb_dev = str(self.embedding_device or "auto").strip().lower()
        if emb_dev == "cuda":
            emb_dev = "gpu"
        if emb_dev not in _VALID_DEVICES:
            emb_dev = "auto"

        deep_dev = str(self.deep_analysis_device or "auto").strip().lower()
        if deep_dev == "cuda":
            deep_dev = "gpu"
        if deep_dev not in _VALID_DEVICES:
            deep_dev = "auto"

        chat_dev = str(self.chat_device or "auto").strip().lower()
        if chat_dev == "cuda":
            chat_dev = "gpu"
        if chat_dev not in _VALID_DEVICES:
            chat_dev = "auto"

        pdf_b = str(self.pdf_backend or "auto").strip().lower()
        if pdf_b not in _VALID_PDF_BACKENDS:
            pdf_b = "auto"

        q_mode = str(self.qdrant_mode or "embedded_cpu").strip().lower()
        if q_mode not in _VALID_QDRANT_MODES:
            q_mode = "embedded_cpu"

        try:
            threads = max(0, min(64, int(self.ocr_threads or 0)))
        except (TypeError, ValueError):
            threads = 0

        q_url = str(self.qdrant_url or "").strip().rstrip("/")
        return ComputePreferences(
            ocr_device=ocr_dev,
            ocr_threads=threads,
            pdf_backend=pdf_b,
            embedding_device=emb_dev,
            deep_analysis_device=deep_dev,
            chat_device=chat_dev,
            qdrant_mode=q_mode,
            qdrant_url=q_url,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.normalized())


def resolve_compute_settings_path(db_path: Optional[Path | str] = None) -> Optional[Path]:
    explicit = os.getenv("ISTANBULZEMIN_COMPUTE_SETTINGS_PATH", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    if os.getenv("PYTEST_CURRENT_TEST"):
        if db_path and str(db_path).strip() and str(db_path).strip() != ":memory:":
            return Path(str(db_path)).expanduser().resolve().parent / "compute-settings.json"
        return None
    env_work = os.getenv("ISTANBULZEMIN_WORK_DIR", "").strip()
    if env_work:
        return Path(env_work).expanduser().resolve() / "compute-settings.json"
    if db_path and str(db_path).strip() and str(db_path).strip() != ":memory:":
        p_db = Path(str(db_path)).expanduser().resolve()
        if p_db.parent.name.lower() in {"index", "db"}:
            return p_db.parent.parent / "config" / "compute-settings.json"
        return p_db.parent / "compute-settings.json"
    return PROJECT_ROOT / "work" / "compute-settings.json"


def _read_cpu_model_name() -> str:
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                clean = " ".join(str(val or "").split())
                if clean:
                    return clean
        except Exception:
            pass
    return platform.processor() or platform.machine() or "CPU"


def _read_memory_gb() -> tuple[Optional[float], Optional[float]]:
    if os.name == "nt":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                total = round(stat.ullTotalPhys / (1024**3), 1)
                avail = round(stat.ullAvailPhys / (1024**3), 1)
                return total, avail
        except Exception:
            pass
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            vals: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split(":", 1)
                if len(parts) == 2:
                    num = parts[1].strip().split()[0]
                    if num.isdigit():
                        vals[parts[0].strip()] = int(num)
            tot = round(vals["MemTotal"] / (1024 * 1024), 1) if "MemTotal" in vals else None
            avail = round(vals["MemAvailable"] / (1024 * 1024), 1) if "MemAvailable" in vals else None
            return tot, avail
    except Exception:
        pass
    return None, None


def _probe_nvidia_gpus() -> list[dict[str, Any]]:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return []
    try:
        proc = subprocess.run(
            [
                smi,
                "--query-gpu=name,memory.total,memory.free,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            return []
        gpus: list[dict[str, Any]] = []
        for idx, line in enumerate(proc.stdout.splitlines()):
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 4:
                continue
            try:
                vram_tot = int(float(parts[1]))
            except ValueError:
                vram_tot = 0
            try:
                vram_free = int(float(parts[2]))
            except ValueError:
                vram_free = 0
            gpus.append(
                {
                    "index": idx,
                    "name": parts[0],
                    "vendor": "NVIDIA",
                    "vram_total_mb": vram_tot,
                    "vram_free_mb": vram_free,
                    "driver_version": parts[3],
                }
            )
        return gpus
    except Exception:
        return []


def _probe_docling_env(python_path: Optional[str]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "configured": bool(python_path and Path(python_path).is_file()),
        "python_path": str(python_path or ""),
        "torch_version": None,
        "cuda_available": False,
        "cuda_version": None,
        "rapidocr_available": False,
        "error": None,
    }
    if not out["configured"]:
        out["error"] = "Docling Python ortamı bulunamadı."
        return out
    script = (
        "import json; info={}; "
        "\ntry:\n import torch; info['torch']=torch.__version__; info['cuda']=bool(torch.cuda.is_available()); info['cuda_ver']=torch.version.cuda\n"
        "except Exception as e:\n info['torch_err']=str(e)\n"
        "\ntry:\n import rapidocr; info['rapidocr']=True\n"
        "except Exception:\n info['rapidocr']=False\n"
        "print(json.dumps(info))"
    )
    try:
        proc = subprocess.run(
            [str(python_path), "-c", script],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout.strip().splitlines()[-1])
            out["torch_version"] = data.get("torch")
            out["cuda_available"] = bool(data.get("cuda"))
            out["cuda_version"] = data.get("cuda_ver")
            out["rapidocr_available"] = bool(data.get("rapidocr"))
            if data.get("torch_err"):
                out["error"] = str(data.get("torch_err"))
        else:
            out["error"] = (proc.stderr or proc.stdout or "Docling ortamı sorgulanamadı.")[-300:]
    except Exception as exc:
        out["error"] = str(exc)
    return out


class ComputeService:
    """Donanım taraması ve işlem bazlı CPU/GPU seçimi servisi."""

    def __init__(self, engine: Any, settings_path: Optional[Path | str] = None) -> None:
        self.engine = engine
        db_path = getattr(getattr(engine, "catalog", None), "db_path", None)
        self.settings_path: Optional[Path] = (
            Path(settings_path).expanduser().resolve()
            if settings_path
            else resolve_compute_settings_path(db_path)
        )
        self._lock = threading.RLock()
        self._cached_hardware: Optional[dict[str, Any]] = None
        self.preferences = self.load_preferences()
        self.apply_preferences(self.preferences, persist=False, reconnect_qdrant=False)

    def load_preferences(self) -> ComputePreferences:
        struct = getattr(self.engine, "structure_service", None)
        vec = getattr(self.engine, "vector_store", None)
        ol = getattr(self.engine, "ollama", None)
        prov = getattr(self.engine, "provider", None)
        prefs = ComputePreferences(
            ocr_device=getattr(struct, "ocr_device", "auto") or "auto",
            ocr_threads=int(getattr(struct, "ocr_threads", 0) or 0),
            pdf_backend=getattr(struct, "pdf_backend", "auto") or "auto",
            embedding_device=getattr(ol, "embedding_device", "auto") or "auto",
            deep_analysis_device=getattr(ol, "llm_device", "auto") or "auto",
            chat_device=getattr(prov, "ollama_device", "auto") or "auto",
            qdrant_mode="server_cpu" if getattr(vec, "mode", "") == "remote" else "embedded_cpu",
            qdrant_url=str(getattr(vec, "qdrant_url", "") or ""),
        )
        source_path: Optional[Path] = None
        if self.settings_path and self.settings_path.is_file():
            source_path = self.settings_path
        elif not os.getenv("PYTEST_CURRENT_TEST"):
            legacy_path = PROJECT_ROOT / "compute-settings.json"
            if legacy_path.is_file():
                source_path = legacy_path
        if source_path is not None:
            try:
                raw = json.loads(source_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    prefs = ComputePreferences(
                        ocr_device=raw.get("ocr_device", prefs.ocr_device),
                        ocr_threads=raw.get("ocr_threads", prefs.ocr_threads),
                        pdf_backend=raw.get("pdf_backend", prefs.pdf_backend),
                        embedding_device=raw.get("embedding_device", prefs.embedding_device),
                        deep_analysis_device=raw.get("deep_analysis_device", prefs.deep_analysis_device),
                        chat_device=raw.get("chat_device", prefs.chat_device),
                        qdrant_mode=raw.get("qdrant_mode", prefs.qdrant_mode),
                        qdrant_url=raw.get("qdrant_url", prefs.qdrant_url),
                    )
            except Exception:
                pass
        return prefs.normalized()

    def _save_preferences(self, prefs: ComputePreferences) -> None:
        if not self.settings_path:
            return
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.settings_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(prefs.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.settings_path)

    def apply_preferences(
        self,
        prefs: ComputePreferences,
        *,
        persist: bool = True,
        reconnect_qdrant: bool = False,
    ) -> ComputePreferences:
        clean = prefs.normalized()
        with self._lock:
            struct = getattr(self.engine, "structure_service", None)
            if struct is not None:
                struct.ocr_device = clean.ocr_device
                struct.ocr_threads = clean.ocr_threads if clean.ocr_threads > 0 else None
                struct.pdf_backend = clean.pdf_backend

            ol = getattr(self.engine, "ollama", None)
            if ol is not None:
                ol.embedding_device = clean.embedding_device
                ol.llm_device = clean.deep_analysis_device

            prov = getattr(self.engine, "provider", None)
            if prov is not None:
                prov.ollama_device = clean.chat_device

            if reconnect_qdrant:
                self._apply_qdrant_mode(clean)

            self.preferences = clean
            if persist:
                self._save_preferences(clean)
            return clean

    def _apply_qdrant_mode(self, prefs: ComputePreferences) -> None:
        old_vec = getattr(self.engine, "vector_store", None)
        if old_vec is None:
            return
        want_remote = prefs.qdrant_mode == "server_cpu"
        target_url = prefs.qdrant_url or "http://127.0.0.1:6333"
        if want_remote:
            if not _is_safe_qdrant_url(target_url):
                raise ValueError("Qdrant sunucusu yalnızca yerel veya özel ağ adresine (localhost / özel IP) ayarlanabilir.")
            if old_vec.mode == "remote" and (old_vec.qdrant_url or "").rstrip("/") == target_url.rstrip("/"):
                return
            probe_vec = VectorStoreService(
                db_path=old_vec.db_path,
                qdrant_url=target_url,
                collection_name=old_vec.collection_base,
                qdrant_path=old_vec.storage_path,
                embedding_model=old_vec.expected_embedding_model,
                expected_model_digest=old_vec.expected_model_digest,
            )
            if not probe_vec.enabled:
                raise RuntimeError(probe_vec.error_detail or f"Qdrant sunucusuna ({target_url}) bağlanılamadı.")
            self._swap_vector_store(probe_vec)
        else:
            if old_vec.mode in {"embedded", "memory"}:
                return
            profile_qdrant = (getattr(self.engine, "runtime_profile", {}) or {}).get("qdrant_path")
            new_vec = VectorStoreService(
                db_path=old_vec.db_path,
                qdrant_url=None,
                collection_name=old_vec.collection_base,
                qdrant_path=profile_qdrant or old_vec.storage_path,
                embedding_model=old_vec.expected_embedding_model,
                expected_model_digest=old_vec.expected_model_digest,
            )
            self._swap_vector_store(new_vec)

    def _swap_vector_store(self, new_vec: VectorStoreService) -> None:
        old_vec = getattr(self.engine, "vector_store", None)
        self.engine.vector_store = new_vec
        for attr in ("ingestion_service", "retrieval_service", "research_service"):
            svc = getattr(self.engine, attr, None)
            if svc is not None and hasattr(svc, "vector_store"):
                svc.vector_store = new_vec
        cat = getattr(self.engine, "catalog", None)
        if cat is not None and hasattr(cat, "attach_vector_store"):
            cat.attach_vector_store(new_vec)
        if old_vec is not None and old_vec is not new_vec:
            try:
                old_vec.close()
            except Exception:
                pass

    def update_preferences(self, updates: dict[str, Any]) -> dict[str, Any]:
        cur = self.preferences.to_dict()
        for key in ("ocr_device", "ocr_threads", "pdf_backend", "embedding_device", "deep_analysis_device", "chat_device", "qdrant_mode", "qdrant_url"):
            if key in updates and updates[key] is not None:
                cur[key] = updates[key]
        qdrant_changed = (
            str(cur.get("qdrant_mode") or "") != self.preferences.qdrant_mode
            or (str(cur.get("qdrant_url") or "").strip().rstrip("/") != self.preferences.qdrant_url)
        )
        new_prefs = ComputePreferences(**cur).normalized()
        self.apply_preferences(new_prefs, persist=True, reconnect_qdrant=qdrant_changed)
        return self.get_overview(refresh_hardware=False)

    def scan_hardware(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._cached_hardware is not None and not force:
                return dict(self._cached_hardware)

        cpu_name = _read_cpu_model_name()
        logical_cores = os.cpu_count() or 1
        ram_total_gb, ram_avail_gb = _read_memory_gb()
        nvidia_gpus = _probe_nvidia_gpus()

        from services.docling_adapter import DoclingAdapter
        adapter = getattr(getattr(self.engine, "structure_service", None), "docling_adapter", None) or DoclingAdapter()
        docling_env = _probe_docling_env(getattr(adapter, "python_path", None))

        ol = getattr(self.engine, "ollama", None)
        ollama_online = False
        ollama_running: list[dict[str, Any]] = []
        if ol is not None:
            try:
                ollama_online = bool(ol.is_available())
                if ollama_online:
                    ps_resp = httpx.get(
                        f"{ol.base_url}/api/ps",
                        timeout=httpx.Timeout(2.5, connect=1.5),
                        trust_env=False,
                    )
                    if ps_resp.status_code == 200:
                        for m in ps_resp.json().get("models") or []:
                            size_vram = int(m.get("size_vram") or 0)
                            size_tot = int(m.get("size") or 0)
                            ollama_running.append(
                                {
                                    "name": m.get("name"),
                                    "size_mb": round(size_tot / (1024 * 1024), 1),
                                    "vram_mb": round(size_vram / (1024 * 1024), 1),
                                    "processor": (
                                        "100% GPU"
                                        if size_tot > 0 and size_vram >= size_tot
                                        else ("GPU+CPU" if size_vram > 0 else "100% CPU")
                                    ),
                                }
                            )
            except Exception:
                pass

        vec = getattr(self.engine, "vector_store", None)
        local_qdrant_url = (self.preferences.qdrant_url or "http://127.0.0.1:6333").rstrip("/")
        qdrant_http_reachable = False
        try:
            qr = httpx.get(f"{local_qdrant_url}/collections", timeout=httpx.Timeout(0.8, connect=0.5), trust_env=False)
            qdrant_http_reachable = qr.status_code == 200
        except Exception:
            qdrant_http_reachable = False

        hw = {
            "scanned_at": datetime.now(timezone.utc).isoformat(),
            "cpu": {
                "name": cpu_name,
                "logical_cores": logical_cores,
                "recommended_ocr_threads": min(8, max(2, logical_cores // 2)),
            },
            "memory": {
                "total_gb": ram_total_gb,
                "available_gb": ram_avail_gb,
            },
            "gpus": nvidia_gpus,
            "has_nvidia_gpu": len(nvidia_gpus) > 0,
            "docling_env": docling_env,
            "ollama": {
                "online": ollama_online,
                "base_url": getattr(ol, "base_url", "http://127.0.0.1:11434"),
                "running_models": ollama_running,
                "gpu_supported": len(nvidia_gpus) > 0,
            },
            "qdrant": {
                "active_mode": getattr(vec, "mode", "unavailable"),
                "enabled": bool(getattr(vec, "enabled", False)),
                "storage_path": str(getattr(vec, "storage_path", "") or ""),
                "server_url": local_qdrant_url,
                "server_reachable": qdrant_http_reachable,
                "docker_installed": bool(shutil.which("docker")),
                "note": "Qdrant HNSW vektör indeksleme ve arama işlemleri CPU + RAM üzerinde çalışır.",
            },
        }
        with self._lock:
            self._cached_hardware = hw
        return dict(hw)

    def build_workload_catalog(self, hardware: dict[str, Any], prefs: ComputePreferences) -> list[dict[str, Any]]:
        has_gpu = bool(hardware.get("has_nvidia_gpu"))
        gpu_name = (hardware.get("gpus") or [{}])[0].get("name", "GPU") if has_gpu else "NVIDIA GPU yok"
        gpu_vram = (hardware.get("gpus") or [{}])[0].get("vram_total_mb", 0) if has_gpu else 0
        docling = hardware.get("docling_env") or {}
        ocr_cuda_ok = bool(docling.get("cuda_available"))
        cores = int((hardware.get("cpu") or {}).get("logical_cores") or os.cpu_count() or 4)
        rec_threads = int((hardware.get("cpu") or {}).get("recommended_ocr_threads") or min(8, max(2, cores // 2)))
        qdrant = hardware.get("qdrant") or {}

        ocr_gpu_note = (
            f"{gpu_name} ({gpu_vram} MB VRAM) · CUDA hazır"
            if ocr_cuda_ok
            else (
                f"{gpu_name} algılandı ancak Docling ortamında PyTorch CPU ({docling.get('torch_version') or 'bilinmiyor'}) yüklü; seçilirse otomatik CPU'ya düşer"
                if has_gpu
                else "Sistemde CUDA GPU bulunamadı; yalnızca CPU kullanılabilir"
            )
        )

        workloads = [
            {
                "key": "ocr_device",
                "title": "Belge Tarama ve Resim / PDF OCR",
                "description": "Taranmış PDF sayfaları ile PNG/JPG/TIFF resimlerinden metin okuma (Docling + RapidOCR).",
                "current": prefs.ocr_device,
                "options": [
                    {
                        "value": "auto",
                        "label": "Otomatik (Önerilen)",
                        "available": True,
                        "recommended": True,
                        "detail": "CUDA PyTorch varsa GPU, yoksa CPU kullanır.",
                    },
                    {
                        "value": "cpu",
                        "label": f"CPU ({cores} mantıksal çekirdek)",
                        "available": True,
                        "recommended": not ocr_cuda_ok,
                        "detail": "Her zaman hazır; işlemci çekirdekleriyle kararlı OCR.",
                    },
                    {
                        "value": "gpu",
                        "label": "GPU (CUDA)" + ("" if ocr_cuda_ok else " · CPU yedekli"),
                        "available": ocr_cuda_ok,
                        "recommended": ocr_cuda_ok,
                        "detail": ocr_gpu_note,
                    },
                ],
            },
            {
                "key": "pdf_backend",
                "title": "PDF Ayrıştırma Stratejisi",
                "description": "Tarama sırasında PDF sayfalarının hangi motorla çözüleceği.",
                "current": prefs.pdf_backend,
                "options": [
                    {
                        "value": "auto",
                        "label": "Akıllı Otomatik (Önerilen)",
                        "available": True,
                        "recommended": True,
                        "detail": "Metinli PDF'lerde hızlı CPU, taranmış sayfalarda Docling/OCR.",
                    },
                    {
                        "value": "native",
                        "label": "Yalnız Hızlı CPU (Native)",
                        "available": True,
                        "recommended": False,
                        "detail": "OCR çalıştırmadan en hızlı CPU metin çıkarımı.",
                    },
                    {
                        "value": "docling",
                        "label": "Tam Docling Yerleşim + OCR",
                        "available": bool(docling.get("configured")),
                        "recommended": False,
                        "detail": "Tüm PDF'leri tablo/yerleşim analiziyle işler (daha yoğun).",
                    },
                ],
            },
            {
                "key": "ocr_threads",
                "title": "Tarama / OCR CPU İş Parçacığı",
                "description": "CPU üzerinde Docling / RapidOCR çalıştırılırken kullanılacak çekirdek sayısı.",
                "current": str(prefs.ocr_threads),
                "options": [
                    {
                        "value": "0",
                        "label": f"Otomatik ({rec_threads} çekirdek · Önerilen)",
                        "available": True,
                        "recommended": True,
                        "detail": "Sistem çekirdek sayısına göre dengeli eşzamanlılık.",
                    },
                    *[
                        {
                            "value": str(n),
                            "label": f"{n} İş Parçacığı",
                            "available": True,
                            "recommended": False,
                            "detail": f"Maksimum {cores} mantıksal çekirdekten {n} tanesini kullanır.",
                        }
                        for n in (2, 4, 8, 12, 16)
                        if n <= cores
                    ],
                ],
            },
            {
                "key": "embedding_device",
                "title": "Vektörleştirme (Embedding · Ollama)",
                "description": "Belgelerin ve görsel OCR metinlerinin Qdrant vektörlerine dönüştürülmesi.",
                "current": prefs.embedding_device,
                "options": [
                    {
                        "value": "auto",
                        "label": "Otomatik (Ollama · Önerilen)",
                        "available": True,
                        "recommended": True,
                        "detail": "VRAM durumuna göre GPU veya CPU seçer.",
                    },
                    {
                        "value": "gpu",
                        "label": f"GPU ({gpu_name})" if has_gpu else "GPU (Bulunamadı)",
                        "available": has_gpu,
                        "recommended": has_gpu,
                        "detail": f"En hızlı vektörleştirme ({gpu_vram} MB VRAM)." if has_gpu else "NVIDIA GPU algılanmadı.",
                    },
                    {
                        "value": "cpu",
                        "label": "Yalnız CPU (num_gpu=0)",
                        "available": True,
                        "recommended": not has_gpu,
                        "detail": "GPU belleğini serbest bırakır, sistem RAM/CPU kullanır.",
                    },
                ],
            },
            {
                "key": "deep_analysis_device",
                "title": "Derin Analiz (Yerel LLM)",
                "description": "Hafta sonu / arka plan belge ve bölüm anlam kartı üretimi.",
                "current": prefs.deep_analysis_device,
                "options": [
                    {
                        "value": "auto",
                        "label": "Otomatik (Önerilen)",
                        "available": True,
                        "recommended": True,
                        "detail": "VRAM yeterliyse GPU'ya yükler, taşarsa CPU ile paylaşır.",
                    },
                    {
                        "value": "gpu",
                        "label": f"GPU ({gpu_name})" if has_gpu else "GPU (Bulunamadı)",
                        "available": has_gpu,
                        "recommended": has_gpu,
                        "detail": "Tüm katmanları GPU VRAM'e almaya çalışır." if has_gpu else "NVIDIA GPU algılanmadı.",
                    },
                    {
                        "value": "cpu",
                        "label": "Yalnız CPU (num_gpu=0)",
                        "available": True,
                        "recommended": not has_gpu,
                        "detail": "Ekran kartını diğer işlere ayırarak işlemcide çalıştırır.",
                    },
                ],
            },
            {
                "key": "chat_device",
                "title": "Yerel Sohbet ve Araştırma Yanıtları",
                "description": "Sohbet ekranında yerel Ollama modeli ile yanıt ve sorgu planlama üretimi.",
                "current": prefs.chat_device,
                "options": [
                    {
                        "value": "auto",
                        "label": "Otomatik (Önerilen)",
                        "available": True,
                        "recommended": True,
                        "detail": "Ollama otomatik GPU/CPU dengelemesi.",
                    },
                    {
                        "value": "gpu",
                        "label": f"GPU ({gpu_name})" if has_gpu else "GPU (Bulunamadı)",
                        "available": has_gpu,
                        "recommended": has_gpu,
                        "detail": "En düşük yanıt gecikmesi için GPU katmanları." if has_gpu else "NVIDIA GPU algılanmadı.",
                    },
                    {
                        "value": "cpu",
                        "label": "Yalnız CPU (num_gpu=0)",
                        "available": True,
                        "recommended": not has_gpu,
                        "detail": "Modeli GPU kullanmadan sistem belleğinde çalıştırır.",
                    },
                ],
            },
            {
                "key": "qdrant_mode",
                "title": "Qdrant Vektör Veritabanı",
                "description": "Vektör indeksi ve benzerlik araması (Qdrant HNSW motoru CPU + RAM üzerinde çalışır).",
                "current": prefs.qdrant_mode,
                "supports_url": True,
                "url_value": prefs.qdrant_url or qdrant.get("server_url") or "http://127.0.0.1:6333",
                "options": [
                    {
                        "value": "embedded_cpu",
                        "label": "Yerel Gömülü Disk (CPU · Önerilen Kurulumsuz)",
                        "available": True,
                        "recommended": not bool(qdrant.get("server_reachable")),
                        "detail": "Ek sunucu gerekmeden doğrudan diskten CPU+RAM ile çalışır.",
                    },
                    {
                        "value": "server_cpu",
                        "label": "Harici Qdrant Sunucusu / Docker (CPU · HTTP)",
                        "available": bool(qdrant.get("server_reachable")),
                        "recommended": bool(qdrant.get("server_reachable")),
                        "detail": (
                            f"Erişilebilir ({qdrant.get('server_url')}) · Büyük arşivler için önerilir."
                            if qdrant.get("server_reachable")
                            else f"Şu an {qdrant.get('server_url')} yanıt vermiyor (Docker/Qdrant servisi başlatılmalı)."
                        ),
                    },
                ],
            },
        ]
        return workloads

    def get_overview(self, *, refresh_hardware: bool = False) -> dict[str, Any]:
        hw = self.scan_hardware(force=refresh_hardware)
        prefs = self.preferences.normalized()
        return {
            "preferences": prefs.to_dict(),
            "hardware": hw,
            "workloads": self.build_workload_catalog(hw, prefs),
            "settings_path": str(self.settings_path) if self.settings_path else None,
        }
