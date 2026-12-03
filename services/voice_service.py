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


class SpeechModel:
    """EMA Lightning ile yerel CPU Türkçe sesli okuma (TTS) modeli."""

    def __init__(self, models_dir: Path, *, auto_load: bool = True) -> None:
        self.model_dir = Path(models_dir) / "ema"
        self.lock = threading.Lock()
        self.model: Any = None
        self.status: dict[str, str] = {
            "state": "missing",
            "message": f"Sesli okuma modeli henüz indirilmedi · ~{TTS_SIZE_HINT_MB} MB",
        }
        if auto_load and self.has_files() and self.packages_ready():
            self.prepare()

    def packages_ready(self) -> bool:
        return _packages_available("ema_lightning", "torch", "normalizer_tr", "huggingface_hub", "numpy")

    def has_files(self) -> bool:
        return (self.model_dir / ".download-complete").is_file() and all(
            (self.model_dir / filename).is_file() for filename in TTS_MODEL_FILES
        )

    def status_snapshot(self) -> dict[str, Any]:
        with self.lock:
            snap = dict(self.status)
        installed = self.has_files()
        return {
            "id": "ema-lightning",
            "name": "EMA Lightning · Türkçe Sesli Okuma",
            "role": "tts",
            "repo_id": TTS_REPO_ID,
            "size_mb": TTS_SIZE_HINT_MB,
            "sample_rate": TTS_SAMPLE_RATE,
            "installed": installed,
            "disk_bytes": _dir_size_bytes(self.model_dir) if self.model_dir.exists() else 0,
            "packages_ready": self.packages_ready(),
            **snap,
        }

    def prepare(self) -> dict[str, Any]:
        with self.lock:
            if self.status["state"] in ("downloading", "loading", "ready", "speaking"):
                return self.status_snapshot_locked()
            needs_download = not self.has_files()
            self.status = (
                {"state": "downloading", "message": f"Sesli okuma modeli indiriliyor… (~{TTS_SIZE_HINT_MB} MB)"}
                if needs_download
                else {"state": "loading", "message": "Sesli okuma modeli belleğe yükleniyor…"}
            )
            threading.Thread(target=self._prepare_worker, args=(needs_download,), daemon=True).start()
            return self.status_snapshot_locked()

    def status_snapshot_locked(self) -> dict[str, Any]:
        installed = self.has_files()
        return {
            "id": "ema-lightning",
            "name": "EMA Lightning · Türkçe Sesli Okuma",
            "role": "tts",
            "repo_id": TTS_REPO_ID,
            "size_mb": TTS_SIZE_HINT_MB,
            "sample_rate": TTS_SAMPLE_RATE,
            "installed": installed,
            "disk_bytes": _dir_size_bytes(self.model_dir) if self.model_dir.exists() else 0,
            "packages_ready": self.packages_ready(),
            **self.status,
        }

    def _prepare_worker(self, needs_download: bool) -> None:
        def _set_download_msg(msg: str) -> None:
            with self.lock:
                self.status = {"state": "downloading", "message": msg}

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
                    self.status = {"state": "loading", "message": "Sesli okuma modeli belleğe yükleniyor…"}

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
                self.status = {"state": "ready", "message": "Sesli okuma hazır · CPU"}
        except Exception as error:
            traceback.print_exc()
            detail = _short_error_detail(error)
            with self.lock:
                if isinstance(error, ImportError):
                    message = f"Sesli okuma paketleri eksik ({detail})."
                elif self.status.get("state") == "downloading":
                    message = f"Sesli okuma modeli indirilemedi: {detail}"
                else:
                    message = f"Sesli okuma modeli yüklenemedi: {detail}"
                self.status = {"state": "error", "message": message}

    def delete(self) -> dict[str, Any]:
        with self.lock:
            cur_state = self.status.get("state")
            if cur_state in ("downloading", "loading"):
                raise VoiceError(409, "Model şu anda indiriliyor veya yükleniyor, lütfen tamamlanmasını bekleyin.")
            if cur_state == "speaking":
                raise VoiceError(409, "Sesli okuma devam ederken model kaldırılamaz.")
            self.model = None
            if self.model_dir.exists():
                shutil.rmtree(self.model_dir, ignore_errors=True)
            self.status = {
                "state": "missing",
                "message": f"Sesli okuma modeli henüz indirilmedi · ~{TTS_SIZE_HINT_MB} MB",
            }
            return self.status_snapshot_locked()

    def stream(self, raw_text: str) -> Iterator[bytes]:
        clean_text = prepare_text_for_speech(raw_text)
        if not clean_text:
            raise VoiceError(422, "Seslendirilebilir metin bulunamadı.")
        chunks_text = chunk_text_for_speech(clean_text, max_chars=TTS_CHUNK_MAX_CHARS)
        if not chunks_text:
            raise VoiceError(422, "Seslendirilebilir metin bulunamadı.")

        with self.lock:
            cur_state = self.status.get("state")
            if cur_state == "speaking":
                raise VoiceError(409, "Başka bir metin zaten seslendiriliyor.")
            if self.model is None:
                if cur_state in ("downloading", "loading"):
                    raise VoiceError(409, "Sesli okuma modeli hazırlanıyor, lütfen birkaç saniye bekleyin.")
                raise VoiceError(409, "Sesli okuma modeli kurulu değil. Model Ayarları bölümünden indirebilirsiniz.")
            model = self.model
            self.status = {"state": "speaking", "message": "Ses hazırlanıyor…"}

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
                        self.status = {"state": "ready", "message": "Sesli okuma hazır · CPU"}
                    else:
                        self.status = {
                            "state": "missing",
                            "message": f"Sesli okuma modeli henüz indirilmedi · ~{TTS_SIZE_HINT_MB} MB",
                        }

        return _gen()

    def speak_wav(self, raw_text: str) -> bytes:
        buffer = io.BytesIO()
        with closing(self.stream(raw_text)) as chunks:
            first = next(chunks, None)
            if first is None:
                raise VoiceError(422, "Metin seslendirilemedi.")
            with wave.open(buffer, "wb") as sound:
                sound.setparams((1, 2, TTS_SAMPLE_RATE, 0, "NONE", "not compressed"))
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
            "packages_available": {
                "tts": bool(tts.get("packages_ready")),
                "stt": bool(stt.get("packages_ready")),
            },
        }

    def prepare_tts(self) -> dict[str, Any]:
        tts = self.speech.prepare()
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

    def stream_tts(self, text: str) -> Iterator[bytes]:
        return self.speech.stream(text)

    def speak_tts_wav(self, text: str) -> bytes:
        return self.speech.speak_wav(text)

    def start_dictation(self, sample_rate: int) -> dict[str, str]:
        return self.dictation.start(sample_rate)

    def transcribe_dictation(self, session_key: Optional[str], pcm: Optional[bytes] = None) -> dict[str, str]:
        return self.dictation.transcribe(session_key, pcm=pcm)

    def close(self) -> None:
        with self.dictation.lock:
            self.dictation.session = None
