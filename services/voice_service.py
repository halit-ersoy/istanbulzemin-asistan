"""İstanbulzemin AI — Yerel Türkçe Sesli Okuma (TTS) ve Sesli Yazma / Dikte (STT) Servisi."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import site
import subprocess
import sys
import threading
import time
import traceback
from typing import Any, Callable, Iterator, Optional
import wave

from models.settings_model import PROJECT_ROOT, resolve_voice_models_dir

TTS_REPO_ID = "canberkkkkkk/ema-lightning"
TTS_MODEL_FILES = ("config.json", "ema.pt", "decoder.pt")
TTS_SAMPLE_RATE = 48000
TTS_CHUNK_MAX_CHARS = 1500
TTS_MAX_REQUEST_CHARS = 12000
TTS_SIZE_HINT_MB = 34

CLARVIA_REPO_ID = "wite-tech/clarvia-tts-tiny"
CLARVIA_MODEL_FILES = ("config.json", "onnx/model.onnx")
CLARVIA_PHONEMIZER_REPO_ID = "wite-tech/clarvia-phonemizer"
CLARVIA_SAMPLE_RATE = 24000
CLARVIA_SIZE_HINT_MB = 20
CLARVIA_VOICE_MAP = {"female": "female_2", "male": "male_2"}
CLARVIA_PEAK = 0.99

DEFAULT_TTS_VOICE = "female"
TTS_VOICE_LABELS = {"female": "Kadın", "male": "Erkek"}
_CLARVIA_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=[\"'(\[]?[A-ZÇĞİÖŞÜ0-9])")

STT_REPO_ID = "mihuai/turkish-stt-66m-v2"
STT_MODEL_FILES = (
    "config.json",
    "tokens.txt",
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "joiner.int8.onnx",
)
STT_SAMPLE_RATE = 16000
STT_SIZE_HINT_MB = 68

_DICTATION_SESSION_TTL_SEC = 20.0
_PACKAGE_INSTALL_LOCK = threading.Lock()
_TRUSTSTORE_APPLIED = False


class VoiceError(RuntimeError):
    """Sesli okuma veya dikte işlemleri sırasında oluşan HTTP uyumlu hata."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = int(status_code)


def _packages_available(*names: str) -> bool:
    return all(importlib.util.find_spec(name) is not None for name in names)


def _missing_packages(*names: str) -> list[str]:
    return [name for name in names if not _packages_available(name)]


def _short_error_detail(error: BaseException, limit: int = 160) -> str:
    raw = " ".join(str(error or type(error).__name__).split())
    if not raw:
        raw = type(error).__name__
    return raw if len(raw) <= limit else raw[: limit - 1].rstrip() + "…"


def _prepare_hf_environment(cache_base: Path) -> None:
    global _TRUSTSTORE_APPLIED
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    cache_dir = Path(cache_base) / ".hf-cache"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("HF_HOME", str(cache_dir))
    except OSError:
        pass
    if not _TRUSTSTORE_APPLIED:
        _TRUSTSTORE_APPLIED = True
        try:
            importlib.import_module("truststore").inject_into_ssl()
        except Exception:
            pass


def _ensure_voice_packages(
    required_modules: tuple[str, ...],
    *,
    status_callback: Optional[Callable[[str], None]] = None,
) -> None:
    missing = _missing_packages(*required_modules)
    if not missing:
        return

    with _PACKAGE_INSTALL_LOCK:
        missing = _missing_packages(*required_modules)
        if not missing:
            return
        if status_callback is not None:
            status_callback(
                f"Ses Python paketleri kuruluyor ({', '.join(missing)})… İlk kurulum 1-2 dk sürebilir."
            )

        req_voice = PROJECT_ROOT / "requirements-voice.txt"
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
        if req_voice.is_file():
            cmd.extend(["-r", str(req_voice)])
        else:
            cmd.extend(
                [
                    "--extra-index-url",
                    "https://download.pytorch.org/whl/cpu",
                    "ema-lightning==1.1.2",
                    "sherpa-onnx==2.0.3",
                    "huggingface_hub==2.5.0",
                    "normalizer-tr==0.8.2",
                    "torch==2.15.0+cpu",
                ]
            )
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
        )
        importlib.invalidate_caches()
        try:
            site.main()
        except Exception:
            pass
        if proc.returncode != 0:
            lines = [ln.strip() for ln in (proc.stderr or proc.stdout or "").splitlines() if ln.strip()]
            tail = lines[-1] if lines else f"pip çıkış kodu {proc.returncode}"
            raise RuntimeError(f"Paket kurulumu başarısız ({tail})")

        still_missing = _missing_packages(*required_modules)
        if still_missing:
            raise ModuleNotFoundError(", ".join(still_missing))


def _dir_size_bytes(directory: Path) -> int:
    if not directory.exists():
        return 0
    total = 0
    try:
        for item in directory.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    except OSError:
        return total
    return total


def prepare_text_for_speech(text: str) -> str:
    """Markdown ve teknik biçimlendirmeyi Türkçe sesli okumaya uygun akıcı metne dönüştürür."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return ""

    # Kod bloklarını ve satır içi HTML etiketlerini kaldır
    cleaned = re.sub(r"```[\s\S]*?```", " ", raw)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    # [etiket](bağlantı) -> etiket
    cleaned = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r" \1 ", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    # Çıplak URL'leri atla
    cleaned = re.sub(r"https?://\S+", " ", cleaned)
    # Markdown tablo ayırıcı satırlarını (|---|---|) temizle, hücre ayırıcılarını virgül yap
    lines: list[str] = []
    for line in cleaned.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if re.fullmatch(r"[\|\-\:\s]+", stripped):
            continue
        if stripped.startswith("|") or "|" in stripped:
            cells = [c.strip() for c in stripped.strip("|").split("|") if c.strip()]
            if cells:
                lines.append(", ".join(cells) + ".")
            continue
        # Başlıklar, liste işaretleri, alıntılar
        stripped = re.sub(r"^\s{0,3}(?:#{1,6}|>+|\*|-|\+)\s+", "", stripped)
        stripped = re.sub(r"^\s*\d{1,3}[.)]\s+", "", stripped)
        lines.append(stripped)

    joined = " ".join(lines)
    # Vurgular ve satır içi kod
    joined = re.sub(r"`([^`]+)`", r"\1", joined)
    joined = re.sub(r"(\*\*|__|~~|\*|_)", "", joined)
    # Çoklu noktalama ve boşluk sadeleştirme
    joined = re.sub(r"\s+([,.;:!?])", r"\1", joined)
    joined = re.sub(r"\s+", " ", joined).strip()
    return joined


def chunk_text_for_speech(text: str, max_chars: int = TTS_CHUNK_MAX_CHARS) -> list[str]:
    """Uzun metinleri cümle/kelime sınırlarını koruyarak model sınırının altında parçalara böler."""
    clean = " ".join(str(text or "").split())
    if not clean:
        return []
    limit = max(200, int(max_chars))
    if len(clean) <= limit:
        return [clean]

    sentences = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", clean) if s.strip()]
    chunks: list[str] = []
    current = ""

    def _flush() -> None:
        nonlocal current
        if current.strip():
            chunks.append(current.strip())
            current = ""

    for sentence in sentences:
        if len(sentence) <= limit:
            candidate = f"{current} {sentence}".strip() if current else sentence
            if len(candidate) <= limit:
                current = candidate
            else:
                _flush()
                current = sentence
            continue

        _flush()
        # Uzun cümleyi önce yan tümcelere, gerekirse kelimelere böl
        words = sentence.split(" ")
        part = ""
        for word in words:
            if len(word) > limit:
                if part:
                    chunks.append(part.strip())
                    part = ""
                for idx in range(0, len(word), limit):
                    chunks.append(word[idx : idx + limit])
                continue
            cand_part = f"{part} {word}".strip() if part else word
            if len(cand_part) <= limit:
                part = cand_part
            else:
                if part:
                    chunks.append(part.strip())
                part = word
        if part:
            current = part

    _flush()
    return chunks


def _clarvia_sentences(text: str) -> list[str]:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if cleaned and not re.search(r"[.!?…,;:][\"'”’)\]»]*$", cleaned):
        cleaned += "."
    return [part for part in _CLARVIA_SENTENCE_END.split(cleaned) if re.search(r"\w", part)]


def normalize_tts_voice(voice: Optional[str]) -> str:
    val = str(voice or "").strip().lower()
    if val in ("male", "erkek", "m"):
        return "male"
    return "female"


class SpeechModel:
    """Yerel CPU Türkçe sesli okuma (TTS) modeli (EMA Lightning · Kadın ve Clarvia TTS · Erkek/Kadın)."""

    def __init__(self, models_dir: Path, *, auto_load: bool = True) -> None:
        self.models_root = Path(models_dir)
        self.model_dir = self.models_root / "ema"
        self.clarvia_dir = self.models_root / "clarvia-tts"
        self.prefs_path = self.models_root / "voice-preferences.json"
        self.lock = threading.Lock()
        self.voice_gender: str = self._load_voice_preference()
        self.model: Any = None
        self.clarvia_session: Any = None
        self.clarvia_config: dict[str, Any] = {}
        self.clarvia_phonemizer: Any = None
        self._ema_status: dict[str, str] = {
            "state": "missing",
            "message": f"Sesli okuma modeli henüz indirilmedi · ~{TTS_SIZE_HINT_MB} MB",
        }
        self._clarvia_status: dict[str, str] = {
            "state": "missing",
            "message": f"Erkek sesi modeli henüz indirilmedi · ~{CLARVIA_SIZE_HINT_MB} MB",
        }
        self.status: dict[str, str] = dict(
            self._clarvia_status if self.voice_gender == "male" else self._ema_status
        )
        if auto_load:
            if self.has_ema_files() and self.ema_packages_ready():
                self.prepare(voice="female")
            if self.has_clarvia_files() and self.clarvia_packages_ready():
                if self.voice_gender == "male" or not self.has_ema_files():
                    self.prepare(voice="male")

    def _load_voice_preference(self) -> str:
        try:
            if self.prefs_path.is_file():
                data = json.loads(self.prefs_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and str(data.get("tts_voice") or "").strip().lower() in {"female", "male"}:
                    return str(data["tts_voice"]).strip().lower()
        except Exception:
            pass
        return DEFAULT_TTS_VOICE

    def _save_voice_preference(self, voice_gender: str) -> None:
        try:
            self.prefs_path.parent.mkdir(parents=True, exist_ok=True)
            self.prefs_path.write_text(
                json.dumps({"tts_voice": voice_gender}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def packages_ready(self, backend: Optional[str] = None) -> bool:
        target = backend or self._resolve_backend(self.voice_gender)
        if target == "clarvia":
            return self.clarvia_packages_ready()
        return self.ema_packages_ready()

    def ema_packages_ready(self) -> bool:
        return _packages_available("ema_lightning", "torch", "normalizer_tr", "huggingface_hub", "numpy")

    def clarvia_packages_ready(self) -> bool:
        return _packages_available("onnxruntime", "numpy", "huggingface_hub")

    def has_files(self, backend: Optional[str] = None) -> bool:
        target = backend or self._resolve_backend(self.voice_gender)
        if target == "clarvia":
            return self.has_clarvia_files()
        return self.has_ema_files()

    def has_ema_files(self) -> bool:
        return (self.model_dir / ".download-complete").is_file() and all(
            (self.model_dir / filename).is_file() for filename in TTS_MODEL_FILES
        )

    def has_clarvia_files(self) -> bool:
        return (
            (self.clarvia_dir / ".download-complete").is_file()
            and all((self.clarvia_dir / filename).is_file() for filename in CLARVIA_MODEL_FILES)
            and (self.clarvia_dir / "phonemizer" / "clarvia_phonemizer" / "__init__.py").is_file()
        )

    def _resolve_backend(self, voice_gender: Optional[str] = None) -> str:
        gender = normalize_tts_voice(voice_gender or self.voice_gender)
        if gender == "male":
            return "clarvia"
        if self.has_ema_files():
            return "ema"
        if self.has_clarvia_files():
            return "clarvia"
        if self.ema_packages_ready():
            return "ema"
        return "ema"

    def get_sample_rate(self, voice: Optional[str] = None) -> int:
        backend = self._resolve_backend(voice or self.voice_gender)
        if backend == "clarvia":
            cfg_sr = int(self.clarvia_config.get("sample_rate") or CLARVIA_SAMPLE_RATE) if self.clarvia_config else CLARVIA_SAMPLE_RATE
            return cfg_sr
        return TTS_SAMPLE_RATE

    def set_voice_gender(self, voice_gender: str) -> dict[str, Any]:
        clean = str(voice_gender or "").strip().lower()
        if clean not in TTS_VOICE_LABELS:
            raise VoiceError(400, "Geçersiz ses tonu. 'female' (Kadın) veya 'male' (Erkek) seçilebilir.")
        should_autoload_backend: Optional[str] = None
        with self.lock:
            self.voice_gender = clean
            self._save_voice_preference(clean)
            backend = self._resolve_backend(clean)
            if backend == "clarvia":
                if self.clarvia_session is not None:
                    self._clarvia_status = {
                        "state": "ready",
                        "message": f"Sesli okuma hazır ({TTS_VOICE_LABELS[clean]}) · CPU",
                    }
                elif self.has_clarvia_files() and self._clarvia_status.get("state") not in ("downloading", "loading"):
                    should_autoload_backend = "clarvia"
                elif self._clarvia_status.get("state") == "missing":
                    self._clarvia_status = {
                        "state": "missing",
                        "message": f"{TTS_VOICE_LABELS[clean]} sesi için Clarvia TTS henüz indirilmedi · ~{CLARVIA_SIZE_HINT_MB} MB",
                    }
                self.status = dict(self._clarvia_status)
            else:
                if self.model is not None:
                    self._ema_status = {
                        "state": "ready",
                        "message": "Sesli okuma hazır (Kadın) · CPU",
                    }
                elif self.has_ema_files() and self._ema_status.get("state") not in ("downloading", "loading"):
                    should_autoload_backend = "ema"
                self.status = dict(self._ema_status)
        if should_autoload_backend is not None:
            self.prepare(voice=clean)
        return self.status_snapshot()

    def status_snapshot(self) -> dict[str, Any]:
        with self.lock:
            return self.status_snapshot_locked()

    def status_snapshot_locked(self) -> dict[str, Any]:
        gender = self.voice_gender
        backend = self._resolve_backend(gender)
        ema_inst = self.has_ema_files()
        clarvia_inst = self.has_clarvia_files()
        if backend == "clarvia":
            cur_status = dict(self._clarvia_status)
            if cur_status.get("state") == "ready":
                cur_status["message"] = f"Sesli okuma hazır ({TTS_VOICE_LABELS[gender]}) · CPU"
            elif cur_status.get("state") == "missing":
                cur_status["message"] = f"{TTS_VOICE_LABELS[gender]} sesi henüz indirilmedi · ~{CLARVIA_SIZE_HINT_MB} MB"
            self.status = cur_status
            return {
                "id": "clarvia-tts-tiny",
                "backend": "clarvia-tts",
                "name": f"Clarvia TTS · Türkçe {TTS_VOICE_LABELS[gender]} Sesi",
                "role": "tts",
                "repo_id": CLARVIA_REPO_ID,
                "size_mb": CLARVIA_SIZE_HINT_MB,
                "sample_rate": int(self.clarvia_config.get("sample_rate") or CLARVIA_SAMPLE_RATE) if self.clarvia_config else CLARVIA_SAMPLE_RATE,
                "installed": clarvia_inst,
                "any_installed": ema_inst or clarvia_inst,
                "ema_installed": ema_inst,
                "clarvia_installed": clarvia_inst,
                "disk_bytes": (_dir_size_bytes(self.model_dir) if self.model_dir.exists() else 0)
                + (_dir_size_bytes(self.clarvia_dir) if self.clarvia_dir.exists() else 0),
                "packages_ready": self.clarvia_packages_ready(),
                "voice_gender": gender,
                "voice_label": TTS_VOICE_LABELS[gender],
                "available_voices": [
                    {"id": "female", "label": "Kadın"},
                    {"id": "male", "label": "Erkek"},
                ],
                **cur_status,
            }

        cur_status = dict(self._ema_status)
        if cur_status.get("state") == "ready":
            cur_status["message"] = "Sesli okuma hazır (Kadın) · CPU"
        self.status = cur_status
        return {
            "id": "ema-lightning",
            "backend": "ema-lightning",
            "name": "EMA Lightning · Türkçe Kadın Sesi",
            "role": "tts",
            "repo_id": TTS_REPO_ID,
            "size_mb": TTS_SIZE_HINT_MB,
            "sample_rate": TTS_SAMPLE_RATE,
            "installed": ema_inst,
            "any_installed": ema_inst or clarvia_inst,
            "ema_installed": ema_inst,
            "clarvia_installed": clarvia_inst,
            "disk_bytes": (_dir_size_bytes(self.model_dir) if self.model_dir.exists() else 0)
            + (_dir_size_bytes(self.clarvia_dir) if self.clarvia_dir.exists() else 0),
            "packages_ready": self.ema_packages_ready(),
            "voice_gender": gender,
            "voice_label": TTS_VOICE_LABELS[gender],
            "available_voices": [
                {"id": "female", "label": "Kadın"},
                {"id": "male", "label": "Erkek"},
            ],
            **cur_status,
        }

    def prepare(self, *, voice: Optional[str] = None) -> dict[str, Any]:
        with self.lock:
            target_gender = normalize_tts_voice(voice or self.voice_gender)
            backend = "clarvia" if target_gender == "male" else (
                "clarvia" if (self.has_clarvia_files() and not self.has_ema_files()) else "ema"
            )
            if backend == "clarvia":
                if self._clarvia_status.get("state") in ("downloading", "loading", "ready", "speaking"):
                    return self.status_snapshot_locked()
                needs_download = not self.has_clarvia_files()
                self._clarvia_status = (
                    {"state": "downloading", "message": f"{TTS_VOICE_LABELS[target_gender]} sesi indiriliyor… (~{CLARVIA_SIZE_HINT_MB} MB)"}
                    if needs_download
                    else {"state": "loading", "message": f"{TTS_VOICE_LABELS[target_gender]} sesi belleğe yükleniyor…"}
                )
                if self._resolve_backend(self.voice_gender) == "clarvia":
                    self.status = dict(self._clarvia_status)
                threading.Thread(
                    target=self._prepare_clarvia_worker,
                    args=(needs_download,),
                    daemon=True,
                ).start()
                return self.status_snapshot_locked()

            if self._ema_status.get("state") in ("downloading", "loading", "ready", "speaking"):
                return self.status_snapshot_locked()
            needs_download = not self.has_ema_files()
            self._ema_status = (
                {"state": "downloading", "message": f"Sesli okuma modeli indiriliyor… (~{TTS_SIZE_HINT_MB} MB)"}
                if needs_download
                else {"state": "loading", "message": "Sesli okuma modeli belleğe yükleniyor…"}
            )
            if self._resolve_backend(self.voice_gender) == "ema":
                self.status = dict(self._ema_status)
            threading.Thread(target=self._prepare_worker, args=(needs_download,), daemon=True).start()
            return self.status_snapshot_locked()

    def _prepare_clarvia_worker(self, needs_download: bool) -> None:
        def _set_msg(state: str, msg: str) -> None:
            with self.lock:
                self._clarvia_status = {"state": state, "message": msg}
                if self._resolve_backend(self.voice_gender) == "clarvia":
                    self.status = dict(self._clarvia_status)

        try:
            _ensure_voice_packages(
                ("onnxruntime", "numpy", "huggingface_hub") if needs_download else ("onnxruntime", "numpy"),
                status_callback=lambda m: _set_msg("downloading", m),
            )
            if needs_download:
                _set_msg("downloading", f"Erkek/Kadın sesi modeli indiriliyor… (~{CLARVIA_SIZE_HINT_MB} MB)")
                _prepare_hf_environment(self.models_root)
                snapshot_download = importlib.import_module("huggingface_hub").snapshot_download

                self.clarvia_dir.mkdir(parents=True, exist_ok=True)
                snapshot_download(
                    repo_id=CLARVIA_REPO_ID,
                    revision="main",
                    local_dir=str(self.clarvia_dir),
                    allow_patterns=list(CLARVIA_MODEL_FILES),
                )
                phon_dir = self.clarvia_dir / "phonemizer"
                phon_dir.mkdir(parents=True, exist_ok=True)
                snapshot_download(
                    repo_id=CLARVIA_PHONEMIZER_REPO_ID,
                    revision="main",
                    local_dir=str(phon_dir),
                    allow_patterns=["clarvia_phonemizer/**"],
                )
                (self.clarvia_dir / ".download-complete").touch()
                _set_msg("loading", "Sesli okuma modeli belleğe yükleniyor…")

            phon_path = str(self.clarvia_dir / "phonemizer")
            if phon_path not in sys.path:
                sys.path.insert(0, phon_path)
            importlib.invalidate_caches()
            phonemizer = importlib.import_module("clarvia_phonemizer")
            ort = importlib.import_module("onnxruntime")

            cfg = json.loads((self.clarvia_dir / "config.json").read_text(encoding="utf-8"))
            options = ort.SessionOptions()
            options.intra_op_num_threads = min(4, max(1, os.cpu_count() or 2))
            session = ort.InferenceSession(
                str(self.clarvia_dir / "onnx" / "model.onnx"),
                options,
                providers=["CPUExecutionProvider"],
            )
            with self.lock:
                self.clarvia_config = cfg
                self.clarvia_phonemizer = phonemizer
                self.clarvia_session = session
                label = TTS_VOICE_LABELS.get(self.voice_gender, "Erkek")
                self._clarvia_status = {"state": "ready", "message": f"Sesli okuma hazır ({label}) · CPU"}
                if self._resolve_backend(self.voice_gender) == "clarvia":
                    self.status = dict(self._clarvia_status)
        except Exception as error:
            traceback.print_exc()
            detail = _short_error_detail(error)
            with self.lock:
                if isinstance(error, ImportError):
                    message = f"Clarvia ses paketleri eksik ({detail})."
                elif self._clarvia_status.get("state") == "downloading":
                    message = f"Clarvia ses modeli indirilemedi: {detail}"
                else:
                    message = f"Clarvia ses modeli yüklenemedi: {detail}"
                self._clarvia_status = {"state": "error", "message": message}
                if self._resolve_backend(self.voice_gender) == "clarvia":
                    self.status = dict(self._clarvia_status)

    def _prepare_worker(self, needs_download: bool) -> None:
        def _set_download_msg(msg: str) -> None:
            with self.lock:
                self._ema_status = {"state": "downloading", "message": msg}
                if self._resolve_backend(self.voice_gender) == "ema":
                    self.status = dict(self._ema_status)

        try:
            req_pkgs: tuple[str, ...] = (
                ("ema_lightning", "torch", "normalizer_tr", "numpy", "huggingface_hub")
                if needs_download
                else ("ema_lightning", "torch", "normalizer_tr", "numpy")
            )
            _ensure_voice_packages(req_pkgs, status_callback=_set_download_msg)

            if needs_download:
                _set_download_msg(f"Sesli okuma modeli indiriliyor… (~{TTS_SIZE_HINT_MB} MB)")
                _prepare_hf_environment(self.model_dir.parent)
                snapshot_download = importlib.import_module("huggingface_hub").snapshot_download

                self.model_dir.mkdir(parents=True, exist_ok=True)
                snapshot_download(
                    repo_id=TTS_REPO_ID,
                    revision="main",
                    local_dir=str(self.model_dir),
                    allow_patterns=list(TTS_MODEL_FILES),
                )
                (self.model_dir / ".download-complete").touch()
                with self.lock:
                    self._ema_status = {"state": "loading", "message": "Sesli okuma modeli belleğe yükleniyor…"}
                    if self._resolve_backend(self.voice_gender) == "ema":
                        self.status = dict(self._ema_status)

            torch = importlib.import_module("torch")
            ema_api = importlib.import_module("ema_lightning.api")

            try:
                torch.set_num_threads(min(8, torch.get_num_threads()))
            except Exception:
                pass

            def _local_file(repo_id: str, filename: str) -> str:
                if repo_id != TTS_REPO_ID or filename not in TTS_MODEL_FILES:
                    raise FileNotFoundError(filename)
                return str(self.model_dir / filename)

            has_orig_download = hasattr(ema_api, "hf_hub_download")
            orig_download = getattr(ema_api, "hf_hub_download", None)
            setattr(ema_api, "hf_hub_download", _local_file)
            try:
                model = ema_api.EMA(device="cpu")
            finally:
                if has_orig_download:
                    setattr(ema_api, "hf_hub_download", orig_download)
                else:
                    delattr(ema_api, "hf_hub_download")
            with self.lock:
                self.model = model
                self._ema_status = {"state": "ready", "message": "Sesli okuma hazır (Kadın) · CPU"}
                if self._resolve_backend(self.voice_gender) == "ema":
                    self.status = dict(self._ema_status)
        except Exception as error:
            traceback.print_exc()
            detail = _short_error_detail(error)
            with self.lock:
                if isinstance(error, ImportError):
                    message = f"Sesli okuma paketleri eksik ({detail})."
                elif self._ema_status.get("state") == "downloading":
                    message = f"Sesli okuma modeli indirilemedi: {detail}"
                else:
                    message = f"Sesli okuma modeli yüklenemedi: {detail}"
                self._ema_status = {"state": "error", "message": message}
                if self._resolve_backend(self.voice_gender) == "ema":
                    self.status = dict(self._ema_status)

    def delete(self) -> dict[str, Any]:
        with self.lock:
            for st in (self._ema_status.get("state"), self._clarvia_status.get("state")):
                if st in ("downloading", "loading"):
                    raise VoiceError(409, "Model şu anda indiriliyor veya yükleniyor, lütfen tamamlanmasını bekleyin.")
                if st == "speaking":
                    raise VoiceError(409, "Sesli okuma devam ederken model kaldırılamaz.")
            self.model = None
            self.clarvia_session = None
            self.clarvia_config = {}
            self.clarvia_phonemizer = None
            if self.model_dir.exists():
                shutil.rmtree(self.model_dir, ignore_errors=True)
            if self.clarvia_dir.exists():
                shutil.rmtree(self.clarvia_dir, ignore_errors=True)
            self._ema_status = {
                "state": "missing",
                "message": f"Sesli okuma modeli henüz indirilmedi · ~{TTS_SIZE_HINT_MB} MB",
            }
            self._clarvia_status = {
                "state": "missing",
                "message": f"{TTS_VOICE_LABELS.get(self.voice_gender, 'Erkek')} sesi henüz indirilmedi · ~{CLARVIA_SIZE_HINT_MB} MB",
            }
            return self.status_snapshot_locked()

    def stream(self, raw_text: str, *, voice: Optional[str] = None) -> Iterator[bytes]:
        clean_text = prepare_text_for_speech(raw_text)
        if not clean_text:
            raise VoiceError(422, "Seslendirilebilir metin bulunamadı.")

        target_gender = normalize_tts_voice(voice or self.voice_gender)
        backend = self._resolve_backend(target_gender)

        if backend == "clarvia":
            with self.lock:
                cur_state = self._clarvia_status.get("state")
                if cur_state == "speaking" or self._ema_status.get("state") == "speaking":
                    raise VoiceError(409, "Başka bir metin zaten seslendiriliyor.")
                if self.clarvia_session is None or self.clarvia_phonemizer is None:
                    if cur_state in ("downloading", "loading"):
                        raise VoiceError(409, "Sesli okuma modeli hazırlanıyor, lütfen birkaç saniye bekleyin.")
                    raise VoiceError(
                        409,
                        f"{TTS_VOICE_LABELS[target_gender]} sesi kurulu değil. Ayarlar → Ses ve Dikte Modelleri bölümünden indirebilirsiniz.",
                    )
                session = self.clarvia_session
                phonemizer = self.clarvia_phonemizer
                cfg = dict(self.clarvia_config)
                self._clarvia_status = {"state": "speaking", "message": "Ses hazırlanıyor…"}
                if self._resolve_backend(self.voice_gender) == "clarvia":
                    self.status = dict(self._clarvia_status)

            voices_list = list(cfg.get("voices") or [])
            desired_name = CLARVIA_VOICE_MAP.get(target_gender, "male_2")
            if desired_name not in voices_list:
                desired_name = "male_1" if target_gender == "male" else "female_1"
            if desired_name not in voices_list:
                raise VoiceError(500, "Clarvia ses yapılandırmasında uygun konuşmacı bulunamadı.")
            voice_idx = voices_list.index(desired_name)
            max_tokens = int(cfg.get("max_tokens") or 512)
            pending = _clarvia_sentences(clean_text)
            if not pending:
                with self.lock:
                    self._clarvia_status = {"state": "ready", "message": f"Sesli okuma hazır ({TTS_VOICE_LABELS[self.voice_gender]}) · CPU"}
                    if self._resolve_backend(self.voice_gender) == "clarvia":
                        self.status = dict(self._clarvia_status)
                raise VoiceError(422, "Seslendirilebilir metin bulunamadı.")

            def _clarvia_gen() -> Iterator[bytes]:
                try:
                    np = importlib.import_module("numpy")
                    queue = list(pending)
                    while queue:
                        sentence = queue.pop(0)
                        try:
                            phones = phonemizer.phonemize(sentence)
                        except ValueError:
                            continue
                        if len(phones.ids) > max_tokens - 12:
                            parts = re.split(r"(?<=[,;:])\s+", sentence)
                            if len(parts) == 1:
                                words = sentence.split()
                                parts = (
                                    [" ".join(words[: len(words) // 2]), " ".join(words[len(words) // 2 :])]
                                    if len(words) > 1
                                    else []
                                )
                            queue = parts + queue
                            continue
                        audio_out, _ = session.run(
                            None,
                            {
                                "tokens": np.asarray([phones.ids], dtype=np.int64),
                                "stress": np.asarray([phones.stress], dtype=np.int64),
                                "voice": np.asarray([voice_idx], dtype=np.int64),
                                "speed": np.asarray([1.0], dtype=np.float32),
                                "pitch_shift": np.asarray([0.0], dtype=np.float32),
                                "pitch_range": np.asarray([1.0], dtype=np.float32),
                            },
                        )
                        samples = np.asarray(audio_out).reshape(-1)
                        if not np.isfinite(samples).all():
                            raise ValueError("Model geçerli ses örneği üretmedi.")
                        if samples.size:
                            loudest = float(np.abs(samples).max())
                            if loudest > CLARVIA_PEAK:
                                samples = samples * (CLARVIA_PEAK / loudest)
                            yield (samples.clip(-1, 1) * 32767).astype("<i2").tobytes()
                finally:
                    with self.lock:
                        if self.clarvia_session is not None:
                            self._clarvia_status = {
                                "state": "ready",
                                "message": f"Sesli okuma hazır ({TTS_VOICE_LABELS[self.voice_gender]}) · CPU",
                            }
                        else:
                            self._clarvia_status = {
                                "state": "missing",
                                "message": f"{TTS_VOICE_LABELS.get(self.voice_gender, 'Erkek')} sesi henüz indirilmedi · ~{CLARVIA_SIZE_HINT_MB} MB",
                            }
                        if self._resolve_backend(self.voice_gender) == "clarvia":
                            self.status = dict(self._clarvia_status)

            return _clarvia_gen()

        chunks_text = chunk_text_for_speech(clean_text, max_chars=TTS_CHUNK_MAX_CHARS)
        if not chunks_text:
            raise VoiceError(422, "Seslendirilebilir metin bulunamadı.")

        with self.lock:
            cur_state = self._ema_status.get("state")
            if cur_state == "speaking" or self._clarvia_status.get("state") == "speaking":
                raise VoiceError(409, "Başka bir metin zaten seslendiriliyor.")
            if self.model is None:
                if cur_state in ("downloading", "loading"):
                    raise VoiceError(409, "Sesli okuma modeli hazırlanıyor, lütfen birkaç saniye bekleyin.")
                raise VoiceError(409, "Sesli okuma modeli kurulu değil. Model Ayarları bölümünden indirebilirsiniz.")
            model = self.model
            self._ema_status = {"state": "speaking", "message": "Ses hazırlanıyor…"}
            if self._resolve_backend(self.voice_gender) == "ema":
                self.status = dict(self._ema_status)

        def _gen() -> Iterator[bytes]:
            try:
                np = importlib.import_module("numpy")

                for text_part in chunks_text:
                    with closing(model.stream(text_part, sample_rate=TTS_SAMPLE_RATE)) as audio_chunks:
                        for chunk in audio_chunks:
                            samples = np.asarray(chunk)
                            if not np.isfinite(samples).all():
                                raise ValueError("Model geçerli ses örneği üretmedi.")
                            if samples.size:
                                yield (samples.clip(-1, 1) * 32767).astype("<i2").tobytes()
            finally:
                with self.lock:
                    if self.model is not None:
                        self._ema_status = {"state": "ready", "message": "Sesli okuma hazır (Kadın) · CPU"}
                    else:
                        self._ema_status = {
                            "state": "missing",
                            "message": f"Sesli okuma modeli henüz indirilmedi · ~{TTS_SIZE_HINT_MB} MB",
                        }
                    if self._resolve_backend(self.voice_gender) == "ema":
                        self.status = dict(self._ema_status)

        return _gen()

    def speak_wav(self, raw_text: str, *, voice: Optional[str] = None) -> bytes:
        buffer = io.BytesIO()
        sample_rate = self.get_sample_rate(voice)
        stream_iter = self.stream(raw_text) if voice is None else self.stream(raw_text, voice=voice)
        with closing(stream_iter) as chunks:
            first = next(chunks, None)
            if first is None:
                raise VoiceError(422, "Metin seslendirilemedi.")
            with wave.open(buffer, "wb") as sound:
                sound.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
                sound.writeframesraw(first)
                for chunk in chunks:
                    sound.writeframesraw(chunk)
        return buffer.getvalue()


@dataclass
class DictationSession:
    key: str
    stream: Any
    sample_rate: int
    last_seen: float
    lines: list[str] = field(default_factory=list)


class DictationModel:
    """Mihu Turkish STT (sherpa-onnx) ile yerel CPU sesli yazma / dikte modeli."""

    def __init__(self, models_dir: Path, *, auto_load: bool = True) -> None:
        self.directory = Path(models_dir) / "mihu-stt"
        self.lock = threading.Lock()
        self.recognizer: Any = None
        self.session: Optional[DictationSession] = None
        self.status: dict[str, str] = {
            "state": "missing",
            "message": f"Dikte modeli henüz indirilmedi · ~{STT_SIZE_HINT_MB} MB",
        }
        if auto_load and self.has_files() and self.packages_ready():
            self.prepare()

    def packages_ready(self) -> bool:
        return _packages_available("sherpa_onnx", "huggingface_hub", "numpy")

    def has_files(self) -> bool:
        return (self.directory / ".download-complete").is_file() and all(
            (self.directory / filename).is_file() for filename in STT_MODEL_FILES
        )

    def status_snapshot(self) -> dict[str, Any]:
        with self.lock:
            return self.status_snapshot_locked()

    def status_snapshot_locked(self) -> dict[str, Any]:
        installed = self.has_files()
        return {
            "id": "mihu-turkish-stt",
            "name": "Mihu Turkish STT · Sesli Yazma (Dikte)",
            "role": "stt",
            "repo_id": STT_REPO_ID,
            "size_mb": STT_SIZE_HINT_MB,
            "sample_rate": STT_SAMPLE_RATE,
            "installed": installed,
            "disk_bytes": _dir_size_bytes(self.directory) if self.directory.exists() else 0,
            "packages_ready": self.packages_ready(),
            **self.status,
        }

    def prepare(self) -> dict[str, Any]:
        with self.lock:
            if self.status["state"] in ("downloading", "loading", "ready"):
                return self.status_snapshot_locked()
            needs_download = not self.has_files()
            self.status = (
                {"state": "downloading", "message": f"Dikte modeli indiriliyor… (~{STT_SIZE_HINT_MB} MB)"}
                if needs_download
                else {"state": "loading", "message": "Dikte modeli belleğe yükleniyor…"}
            )
            threading.Thread(target=self._prepare_worker, args=(needs_download,), daemon=True).start()
            return self.status_snapshot_locked()

    def _prepare_worker(self, needs_download: bool) -> None:
        def _set_download_msg(msg: str) -> None:
            with self.lock:
                self.status = {"state": "downloading", "message": msg}

        try:
            req_pkgs: tuple[str, ...] = (
                ("sherpa_onnx", "numpy", "huggingface_hub")
                if needs_download
                else ("sherpa_onnx", "numpy")
            )
            _ensure_voice_packages(req_pkgs, status_callback=_set_download_msg)
            sherpa_onnx = importlib.import_module("sherpa_onnx")

            if needs_download:
                _set_download_msg(f"Dikte modeli indiriliyor… (~{STT_SIZE_HINT_MB} MB)")
                _prepare_hf_environment(self.directory.parent)
                snapshot_download = importlib.import_module("huggingface_hub").snapshot_download

                self.directory.mkdir(parents=True, exist_ok=True)
                snapshot_download(
                    repo_id=STT_REPO_ID,
                    revision="main",
                    local_dir=str(self.directory),
                    allow_patterns=list(STT_MODEL_FILES),
                )
                (self.directory / ".download-complete").touch()
                with self.lock:
                    self.status = {"state": "loading", "message": "Dikte modeli belleğe yükleniyor…"}

            config = json.loads((self.directory / "config.json").read_text(encoding="utf-8"))
            recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
                tokens=str(self.directory / "tokens.txt"),
                encoder=str(self.directory / "encoder.int8.onnx"),
                decoder=str(self.directory / "decoder.int8.onnx"),
                joiner=str(self.directory / "joiner.int8.onnx"),
                sample_rate=STT_SAMPLE_RATE,
                feature_dim=config["feature_dim"],
                decoding_method=config["decoding_method"],
                max_active_paths=config["max_active_paths"],
                num_threads=1,
                provider="cpu",
                enable_endpoint_detection=True,
                rule2_min_trailing_silence=0.8,
            )
            with self.lock:
                self.recognizer = recognizer
                self.status = {"state": "ready", "message": "Dikte hazır · CPU"}
        except Exception as error:
            traceback.print_exc()
            detail = _short_error_detail(error)
            with self.lock:
                if isinstance(error, ImportError):
                    message = f"Dikte paketleri eksik ({detail})."
                elif self.status.get("state") == "downloading":
                    message = f"Dikte modeli indirilemedi: {detail}"
                else:
                    message = f"Dikte modeli yüklenemedi: {detail}"
                self.status = {"state": "error", "message": message}

    def delete(self) -> dict[str, Any]:
        with self.lock:
            cur_state = self.status.get("state")
            if cur_state in ("downloading", "loading"):
                raise VoiceError(409, "Model şu anda indiriliyor veya yükleniyor, lütfen tamamlanmasını bekleyin.")
            now = time.monotonic()
            if self.session is not None and now - self.session.last_seen < _DICTATION_SESSION_TTL_SEC:
                raise VoiceError(409, "Aktif mikrofon oturumu sürerken dikte modeli kaldırılamaz.")
            self.session = None
            self.recognizer = None
            if self.directory.exists():
                shutil.rmtree(self.directory, ignore_errors=True)
            self.status = {
                "state": "missing",
                "message": f"Dikte modeli henüz indirilmedi · ~{STT_SIZE_HINT_MB} MB",
            }
            return self.status_snapshot_locked()

    def start(self, sample_rate: int) -> dict[str, str]:
        if not isinstance(sample_rate, int) or isinstance(sample_rate, bool) or not 8000 <= sample_rate <= 192000:
            raise VoiceError(400, "Geçersiz mikrofon örnekleme hızı.")
        with self.lock:
            if self.recognizer is None:
                cur_state = self.status.get("state")
                if cur_state in ("downloading", "loading"):
                    raise VoiceError(409, "Dikte modeli hazırlanıyor, lütfen birkaç saniye bekleyin.")
                raise VoiceError(409, "Dikte modeli kurulu değil. Model Ayarları bölümünden indirebilirsiniz.")
            now = time.monotonic()
            if self.session is not None and now - self.session.last_seen < _DICTATION_SESSION_TTL_SEC:
                raise VoiceError(409, "Başka bir mikrofon oturumu zaten açık.")
            self.session = DictationSession(
                key=secrets.token_hex(16),
                stream=self.recognizer.create_stream(),
                sample_rate=sample_rate,
                last_seen=now,
            )
            return {"session": self.session.key}

    def transcribe(self, key: Optional[str], pcm: Optional[bytes] = None) -> dict[str, str]:
        np = importlib.import_module("numpy")

        with self.lock:
            session = self.session
            if session is None or not key or key != session.key:
                raise VoiceError(404, "Mikrofon oturumu bulunamadı.")
            session.last_seen = time.monotonic()
            recognizer, stream = self.recognizer, session.stream
            finishing = pcm is None
            try:
                if finishing:
                    silence = np.zeros(session.sample_rate // 2, np.float32)
                    stream.accept_waveform(session.sample_rate, silence)
                    stream.input_finished()
                else:
                    if len(pcm) < 2 or len(pcm) % 2:
                        raise VoiceError(400, "Geçersiz mikrofon ses verisi.")
                    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
                    stream.accept_waveform(session.sample_rate, samples)
                while recognizer.is_ready(stream):
                    recognizer.decode_stream(stream)
                partial = str(recognizer.get_result(stream) or "").strip()
                if finishing or recognizer.is_endpoint(stream):
                    if partial:
                        session.lines.append(partial)
                    partial = ""
                    if not finishing:
                        recognizer.reset(stream)
                return {"final": " ".join(session.lines), "partial": partial}
            finally:
                if finishing:
                    self.session = None


class VoiceService:
    """Sesli okuma (TTS) ve dikte (STT) modellerini koordine eden üst servis."""

    def __init__(self, models_dir: Optional[Path | str] = None, *, auto_load: bool = True) -> None:
        self.models_dir = Path(models_dir).expanduser() if models_dir else resolve_voice_models_dir()
        self.speech = SpeechModel(self.models_dir, auto_load=auto_load)
        self.dictation = DictationModel(self.models_dir, auto_load=auto_load)

    def get_status(self) -> dict[str, Any]:
        tts = self.speech.status_snapshot()
        stt = self.dictation.status_snapshot()
        return {
            "models_dir": str(self.models_dir),
            "tts": tts,
            "stt": stt,
            "tts_voice": tts.get("voice_gender", DEFAULT_TTS_VOICE),
            "packages_available": {
                "tts": bool(tts.get("packages_ready")),
                "stt": bool(stt.get("packages_ready")),
            },
        }

    def set_tts_voice(self, voice_gender: str) -> dict[str, Any]:
        tts = self.speech.set_voice_gender(voice_gender)
        return {**self.get_status(), "tts": tts, "tts_voice": tts.get("voice_gender", DEFAULT_TTS_VOICE)}

    def get_tts_sample_rate(self, voice: Optional[str] = None) -> int:
        return self.speech.get_sample_rate(voice)

    def prepare_tts(self, *, voice: Optional[str] = None) -> dict[str, Any]:
        tts = self.speech.prepare() if voice is None else self.speech.prepare(voice=voice)
        return {**self.get_status(), "target": "tts", "tts": tts}

    def delete_tts(self) -> dict[str, Any]:
        tts = self.speech.delete()
        return {**self.get_status(), "target": "tts", "deleted": True, "tts": tts}

    def prepare_stt(self) -> dict[str, Any]:
        stt = self.dictation.prepare()
        return {**self.get_status(), "target": "stt", "stt": stt}

    def delete_stt(self) -> dict[str, Any]:
        stt = self.dictation.delete()
        return {**self.get_status(), "target": "stt", "deleted": True, "stt": stt}

    def stream_tts(self, text: str, *, voice: Optional[str] = None) -> Iterator[bytes]:
        if voice is None:
            return self.speech.stream(text)
        return self.speech.stream(text, voice=voice)

    def speak_tts_wav(self, text: str, *, voice: Optional[str] = None) -> bytes:
        if voice is None:
            return self.speech.speak_wav(text)
        return self.speech.speak_wav(text, voice=voice)

    def start_dictation(self, sample_rate: int) -> dict[str, str]:
        return self.dictation.start(sample_rate)

    def transcribe_dictation(self, session_key: Optional[str], pcm: Optional[bytes] = None) -> dict[str, str]:
        return self.dictation.transcribe(session_key, pcm=pcm)

    def close(self) -> None:
        with self.dictation.lock:
            self.dictation.session = None

