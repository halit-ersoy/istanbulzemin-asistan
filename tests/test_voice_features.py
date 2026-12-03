"""İstanbulzemin AI — Yerel Sesli Okuma (TTS), Dikte (STT) ve Model Yönetimi Testleri."""

from __future__ import annotations

import io
import json
from pathlib import Path
import time
import types
from typing import Any
import wave

from fastapi.testclient import TestClient
import numpy as np

from models.settings_model import resolve_voice_models_dir
from services.voice_service import (
    DictationModel,
    STT_MODEL_FILES,
    STT_REPO_ID,
    SpeechModel,
    TTS_MODEL_FILES,
    TTS_SAMPLE_RATE,
    VoiceError,
    VoiceService,
    chunk_text_for_speech,
    prepare_text_for_speech,
)
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _login_admin(client: TestClient, vm: MainViewModel) -> None:
    vm.auth_service.ensure_initial_admin()
    resp = client.post("/api/auth/login", json={"email": "admin@istanbulzemin.com", "password": "12345678"})
    assert resp.status_code == 200, resp.text


def test_resolve_voice_models_dir_respects_env(monkeypatch, tmp_path: Path) -> None:
    custom = tmp_path / "custom-voice"
    monkeypatch.setenv("ISTANBULZEMIN_VOICE_MODELS_DIR", str(custom))
    assert resolve_voice_models_dir() == custom
    monkeypatch.delenv("ISTANBULZEMIN_VOICE_MODELS_DIR", raising=False)
    # pytest içinde gerçek D:\SourceFiles\models\voice yoluna yazmaz
    resolved = resolve_voice_models_dir()
    assert resolved.name == "test-voice-models"


def test_prepare_and_chunk_text_for_speech() -> None:
    md = """
# Proje Özeti

Bu bölüm **İstanbulzemin** [ana sayfa](https://istanbulzemin.com) bilgisini içerir.

| Alan | Değer |
| --- | --- |
| Derinlik | 24 m |

```python
print("gizli kod")
```

Sonuç olarak `fore kazık` uygulaması tamamlandı.
"""
    clean = prepare_text_for_speech(md)
    assert "Proje Özeti" in clean
    assert "İstanbulzemin ana sayfa bilgisini içerir." in clean
    assert "Alan, Değer." in clean
    assert "Derinlik, 24 m." in clean
    assert "print" not in clean
    assert "https://" not in clean
    assert "fore kazık uygulaması tamamlandı." in clean

    long_text = " ".join(f"{i}. Cümle burada yer almaktadır." for i in range(1, 140))
    chunks = chunk_text_for_speech(long_text, max_chars=400)
    assert len(chunks) > 2
    assert all(0 < len(c) <= 400 for c in chunks)


def test_voice_service_tts_and_stt_lifecycle(monkeypatch, tmp_path: Path) -> None:
    fake_ema_loaded = {"calls": 0}
    fake_stt_loaded = {"calls": 0}

    def fake_snapshot_download(*, repo_id: str, revision: str, local_dir: str, allow_patterns: list[str]) -> str:
        target = Path(local_dir)
        target.mkdir(parents=True, exist_ok=True)
        for fname in allow_patterns:
            p = target / fname
            if fname == "config.json" and repo_id == STT_REPO_ID:
                p.write_text(
                    json.dumps({"feature_dim": 80, "decoding_method": "greedy_search", "max_active_paths": 4}),
                    encoding="utf-8",
                )
            else:
                p.write_bytes(b"stub-weight")
        return str(target)

    class _FakeEMA:
        def __init__(self, device: str = "cpu") -> None:
            fake_ema_loaded["calls"] += 1
            self.device = device

        def stream(self, text: str, sample_rate: int = 48000):
            def _gen():
                yield np.array([0.0, 0.25, -0.25, 0.5], dtype=np.float32)
                yield np.array([-0.5, 0.1], dtype=np.float32)
            return _gen()

    class _FakeStream:
        def __init__(self) -> None:
            self.text = ""
            self.finished = False

        def accept_waveform(self, sample_rate: int, samples: Any) -> None:
            if len(samples) > 0:
                self.text = "merhaba istanbul"

        def input_finished(self) -> None:
            self.finished = True

    class _FakeRecognizer:
        @classmethod
        def from_transducer(cls, **kwargs: Any) -> "_FakeRecognizer":
            fake_stt_loaded["calls"] += 1
            return cls()

        def create_stream(self) -> _FakeStream:
            return _FakeStream()

        def is_ready(self, stream: _FakeStream) -> bool:
            return False

        def decode_stream(self, stream: _FakeStream) -> None:
            return None

        def get_result(self, stream: _FakeStream) -> str:
            return stream.text

        def is_endpoint(self, stream: _FakeStream) -> bool:
            return False

        def reset(self, stream: _FakeStream) -> None:
            stream.text = ""

    fake_ema_api = types.ModuleType("ema_lightning.api")
    fake_ema_api.hf_hub_download = lambda *a, **kw: ""
    fake_ema_api.EMA = _FakeEMA
    fake_ema_pkg = types.ModuleType("ema_lightning")
    fake_ema_pkg.api = fake_ema_api

    fake_sherpa = types.ModuleType("sherpa_onnx")
    fake_sherpa.OnlineRecognizer = _FakeRecognizer

    fake_hf = types.ModuleType("huggingface_hub")
    fake_hf.snapshot_download = fake_snapshot_download

    fake_torch = types.ModuleType("torch")
    fake_torch.get_num_threads = lambda: 4
    fake_torch.set_num_threads = lambda n: None

    import sys
    monkeypatch.setitem(sys.modules, "ema_lightning", fake_ema_pkg)
    monkeypatch.setitem(sys.modules, "ema_lightning.api", fake_ema_api)
    monkeypatch.setitem(sys.modules, "sherpa_onnx", fake_sherpa)
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr("services.voice_service._packages_available", lambda *names: True)

    svc = VoiceService(models_dir=tmp_path, auto_load=False)
    st0 = svc.get_status()
    assert st0["tts"]["state"] == "missing"
    assert st0["stt"]["state"] == "missing"

    # TTS indir & hazır olana kadar bekle
    svc.prepare_tts()
    for _ in range(200):
        if svc.get_status()["tts"]["state"] in ("ready", "error"):
            break
        time.sleep(0.02)
    tts_st = svc.get_status()["tts"]
    assert tts_st["state"] == "ready"
    assert tts_st["installed"] is True
    assert fake_ema_loaded["calls"] == 1
    assert all((tmp_path / "ema" / f).is_file() for f in TTS_MODEL_FILES)

    # PCM akışı ve WAV çıktısı
    pcm_chunks = list(svc.stream_tts("Merhaba **dünya**!"))
    assert sum(len(c) for c in pcm_chunks) == 12  # 6 int16 sample -> 12 bytes
    wav_bytes = svc.speak_tts_wav("Kısa test metni.")
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == TTS_SAMPLE_RATE
        assert wf.getsampwidth() == 2
        assert wf.getnframes() == 6

    # STT indir & hazır olana kadar bekle
    svc.prepare_stt()
    for _ in range(200):
        if svc.get_status()["stt"]["state"] in ("ready", "error"):
            break
        time.sleep(0.02)
    stt_st = svc.get_status()["stt"]
    assert stt_st["state"] == "ready"
    assert stt_st["installed"] is True
    assert fake_stt_loaded["calls"] == 1
    assert all((tmp_path / "mihu-stt" / f).is_file() for f in STT_MODEL_FILES)

    # Dikte oturumu
    started = svc.start_dictation(16000)
    key = started["session"]
    pcm_in = (np.ones(1600, dtype=np.int16) * 500).tobytes()
    mid = svc.transcribe_dictation(key, pcm_in)
    assert mid == {"final": "", "partial": "merhaba istanbul"}
    end = svc.transcribe_dictation(key, None)
    assert end == {"final": "merhaba istanbul", "partial": ""}

    # Silme işlemleri
    del_tts = svc.delete_tts()
    assert del_tts["tts"]["state"] == "missing"
    assert not (tmp_path / "ema").exists()

    del_stt = svc.delete_stt()
    assert del_stt["stt"]["state"] == "missing"
    assert not (tmp_path / "mihu-stt").exists()


def test_voice_api_endpoints_and_csp(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ISTANBULZEMIN_VOICE_MODELS_DIR", str(tmp_path / "voice-store"))
    vm = MainViewModel(db_path=":memory:")
    try:
        speech_model: SpeechModel = vm.voice_service.speech
        dictation_model: DictationModel = vm.voice_service.dictation
        # Mock SpeechModel & DictationModel behavior directly on vm.voice_service
        monkeypatch.setattr(speech_model, "prepare", lambda: speech_model.status_snapshot())
        monkeypatch.setattr(dictation_model, "prepare", lambda: dictation_model.status_snapshot())

        app = create_app(vm, enforce_auth=True)
        client = TestClient(app)

        # CSP & static assets
        home = client.get("/")
        assert home.status_code == 200
        csp = home.headers.get("content-security-policy") or ""
        assert "media-src 'self' blob:" in csp
        assert "worker-src 'self'" in csp
        assert "voice-model-settings-card" in home.text
        assert "voice-mic-btn" in home.text

        worklet = client.get("/static/microphone-worklet.js")
        assert worklet.status_code == 200
        assert "registerProcessor" in worklet.text

        # Status open for UI initialization
        st = client.get("/api/voice/status")
        assert st.status_code == 200
        assert st.json()["tts"]["state"] == "missing"
        assert st.json()["stt"]["state"] == "missing"

        # Auth enforced on model downloads & deletes
        assert client.post("/api/voice/tts/download").status_code == 401
        assert client.delete("/api/voice/tts/model").status_code == 401
        assert client.post("/api/voice/stt/download").status_code == 401
        assert client.delete("/api/voice/stt/model").status_code == 401

        _login_admin(client, vm)
        assert client.post("/api/voice/tts/download").status_code == 202
        assert client.post("/api/voice/stt/download").status_code == 202

        # Mock ready playback & dictation
        monkeypatch.setattr(speech_model, "stream", lambda text: iter([b"\x01\x00\x02\x00", b"\x03\x00\x04\x00"]))
        stream_resp = client.post("/api/voice/tts/stream", json={"text": "Deneme cevabı"})
        assert stream_resp.status_code == 200
        assert stream_resp.headers.get("x-audio-sample-rate") == str(TTS_SAMPLE_RATE)
        assert stream_resp.content == b"\x01\x00\x02\x00\x03\x00\x04\x00"

        monkeypatch.setattr(speech_model, "speak_wav", lambda text: b"RIFFfakewav")
        wav_resp = client.post("/api/voice/tts/speak", json={"text": "Deneme"})
        assert wav_resp.status_code == 200
        assert wav_resp.headers.get("content-type", "").startswith("audio/wav")

        monkeypatch.setattr(dictation_model, "start", lambda sr: {"session": "sess-123"})
        monkeypatch.setattr(
            dictation_model,
            "transcribe",
            lambda key, pcm=None: {"final": "test", "partial": ""} if pcm is None else {"final": "", "partial": "tes"},
        )
        d_start = client.post("/api/voice/dictation/start", json={"sample_rate": 16000})
        assert d_start.status_code == 201
        assert d_start.json() == {"session": "sess-123"}

        # Odd byte length fails with 400
        bad_audio = client.post(
            "/api/voice/dictation/audio",
            headers={"X-Dictation-Session": "sess-123"},
            content=b"\x00\x01\x02",
        )
        assert bad_audio.status_code == 400

        d_audio = client.post(
            "/api/voice/dictation/audio",
            headers={"X-Dictation-Session": "sess-123"},
            content=b"\x00\x00\x01\x00",
        )
        assert d_audio.status_code == 200
        assert d_audio.json() == {"final": "", "partial": "tes"}

        d_stop = client.post(
            "/api/voice/dictation/stop",
            headers={"X-Dictation-Session": "sess-123"},
        )
        assert d_stop.status_code == 200
        assert d_stop.json() == {"final": "test", "partial": ""}

        # Missing TTS/STT raises VoiceError -> 409/404 mapped cleanly
        def _raise_conflict(*args: Any, **kwargs: Any) -> Any:
            raise VoiceError(409, "Model kurulu değil.")

        monkeypatch.setattr(speech_model, "stream", _raise_conflict)
        err_resp = client.post("/api/voice/tts/stream", json={"text": "Merhaba"})
        assert err_resp.status_code == 409
    finally:
        vm.close()


def test_voice_auto_installs_missing_packages_and_surfaces_pip_error(monkeypatch, tmp_path: Path) -> None:
    import subprocess
    import services.voice_service as vs

    # 1. Başarılı otomatik pip kurulumu akışı
    state = {"installed": False}
    pip_calls: list[list[str]] = []
    status_updates: list[str] = []

    def fake_packages_available(*names: str) -> bool:
        _ = names
        return state["installed"]

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        pip_calls.append(cmd)
        state["installed"] = True
        return subprocess.CompletedProcess(cmd, 0, stdout="Successfully installed", stderr="")

    monkeypatch.setattr("services.voice_service._packages_available", fake_packages_available)
    monkeypatch.setattr("services.voice_service.subprocess.run", fake_run)

    vs._ensure_voice_packages(
        ("sherpa_onnx", "huggingface_hub"),
        status_callback=status_updates.append,
    )
    assert len(pip_calls) == 1
    assert any("requirements-voice.txt" in arg for arg in pip_calls[0])
    assert status_updates and "kuruluyor" in status_updates[0]

    # 2. pip hatası kullanıcıya net biçimde aktarılmalı
    state["installed"] = False

    def fake_fail_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ERROR: Could not find a version")

    monkeypatch.setattr("services.voice_service.subprocess.run", fake_fail_run)
    svc = VoiceService(models_dir=tmp_path, auto_load=False)
    svc.prepare_stt()
    for _ in range(200):
        if svc.get_status()["stt"]["state"] in ("ready", "error"):
            break
        time.sleep(0.02)
    stt_err = svc.get_status()["stt"]
    assert stt_err["state"] == "error"
    assert "Could not find a version" in stt_err["message"]


def test_voice_gender_preference_clarvia_and_sample_rate(monkeypatch, tmp_path: Path) -> None:
    import sys
    from services.voice_service import (
        CLARVIA_MODEL_FILES,
        CLARVIA_PHONEMIZER_REPO_ID,
        CLARVIA_REPO_ID,
        CLARVIA_SAMPLE_RATE,
        CLARVIA_VOICE_MAP,
        TTS_SAMPLE_RATE,
    )

    seen_voice_indices: list[int] = []

    def fake_snapshot_download(*, repo_id: str, revision: str, local_dir: str, allow_patterns: list[str] | None = None) -> str:
        target = Path(local_dir)
        target.mkdir(parents=True, exist_ok=True)
        if repo_id == CLARVIA_REPO_ID:
            onnx_file = target / "onnx" / "model.onnx"
            onnx_file.parent.mkdir(parents=True, exist_ok=True)
            onnx_file.write_bytes(b"stub-clarvia-onnx")
            (target / "config.json").write_text(
                json.dumps(
                    {
                        "sample_rate": CLARVIA_SAMPLE_RATE,
                        "max_tokens": 512,
                        "voices": ["female_1", "female_2", "male_1", "male_2"],
                    }
                ),
                encoding="utf-8",
            )
            assert set(CLARVIA_MODEL_FILES) == {"config.json", "onnx/model.onnx"}
        elif repo_id == CLARVIA_PHONEMIZER_REPO_ID:
            pkg_dir = target / "clarvia_phonemizer"
            pkg_dir.mkdir(parents=True, exist_ok=True)
            (pkg_dir / "__init__.py").write_text(
                "import types\n"
                "def phonemize(sentence):\n"
                "    return types.SimpleNamespace(ids=[1, 2, 3, 4], stress=[0, 0, 0, 0])\n",
                encoding="utf-8",
            )
        return str(target)

    class _FakeSessionOptions:
        def __init__(self) -> None:
            self.intra_op_num_threads = 1

    class _FakeOnnxSession:
        def __init__(self, path: str, options: Any = None, providers: list[str] | None = None) -> None:
            self.path = path
            self.options = options
            self.providers = providers or []

        def run(self, outputs: Any, feeds: dict[str, Any]) -> tuple[np.ndarray, None]:
            seen_voice_indices.append(int(np.asarray(feeds["voice"]).reshape(-1)[0]))
            audio = np.array([0.0, 0.2, -0.2, 0.4, -0.4, 0.1], dtype=np.float32)
            return audio, None

    fake_hf = types.ModuleType("huggingface_hub")
    fake_hf.snapshot_download = fake_snapshot_download
    fake_ort = types.ModuleType("onnxruntime")
    fake_ort.SessionOptions = _FakeSessionOptions
    fake_ort.InferenceSession = _FakeOnnxSession

    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setattr(
        "services.voice_service._packages_available",
        lambda *names: all(n in {"onnxruntime", "numpy", "huggingface_hub"} for n in names),
    )

    store_dir = tmp_path / "clarvia-store"
    svc = VoiceService(models_dir=store_dir, auto_load=False)
    assert svc.get_status()["tts_voice"] == "female"

    # Erkek sesine geçiş tercih dosyasına yazılmalı
    pref_res = svc.set_tts_voice("male")
    assert pref_res["tts_voice"] == "male"
    assert pref_res["tts"]["voice_gender"] == "male"
    assert pref_res["tts"]["backend"] == "clarvia-tts"
    assert (store_dir / "voice-preferences.json").is_file()

    # Clarvia yalnızca onnxruntime + numpy + huggingface_hub ile indirilebilmeli (torch/ema_lightning gerekmez)
    svc.prepare_tts(voice="male")
    for _ in range(200):
        if svc.get_status()["tts"]["state"] in ("ready", "error"):
            break
        time.sleep(0.02)

    st_male = svc.get_status()["tts"]
    assert st_male["state"] == "ready", st_male
    assert st_male["installed"] is True
    assert st_male["backend"] == "clarvia-tts"
    assert st_male["sample_rate"] == CLARVIA_SAMPLE_RATE
    assert svc.get_tts_sample_rate("male") == CLARVIA_SAMPLE_RATE

    wav_male = svc.speak_tts_wav("Merhaba erkek ses testi.", voice="male")
    with wave.open(io.BytesIO(wav_male), "rb") as wf:
        assert wf.getframerate() == CLARVIA_SAMPLE_RATE
        assert wf.getnchannels() == 1
        assert wf.getnframes() == 6

    # Yeni VoiceService örneği kayıtlı "male" tercihini okumalı ve yüklü Clarvia modelini otomatik yüklemeli
    svc2 = VoiceService(models_dir=store_dir, auto_load=True)
    assert svc2.get_status()["tts_voice"] == "male"
    assert svc2.get_status()["tts"]["backend"] == "clarvia-tts"
    assert svc2.get_status()["tts"]["installed"] is True

    # Kadın sesine Clarvia üzerinden seslendirme geçişi (EMA kurulu değilken fallback)
    for _ in range(200):
        if svc2.get_status()["tts"]["state"] in ("ready", "error"):
            break
        time.sleep(0.02)
    wav_female = svc2.speak_tts_wav("Merhaba kadın ses testi.", voice="female")
    with wave.open(io.BytesIO(wav_female), "rb") as wf:
        assert wf.getframerate() == CLARVIA_SAMPLE_RATE
    # voices = ["female_1", "female_2", "male_1", "male_2"] -> male_2=3, female_2=1
    assert seen_voice_indices[:2] == [3, 1]
    assert CLARVIA_VOICE_MAP["male"] == "male_2"
    assert CLARVIA_VOICE_MAP["female"] == "female_2"

    # Web API tercih + dinamik X-Audio-Sample-Rate kontrolü
    monkeypatch.setenv("ISTANBULZEMIN_VOICE_MODELS_DIR", str(tmp_path / "web-voice"))
    vm = MainViewModel(db_path=":memory:")
    try:
        app = create_app(vm, enforce_auth=True)
        client = TestClient(app)
        home = client.get("/")
        assert home.status_code == 200
        assert "voice-tts-gender-group" in home.text
        assert "settings-voice-gender-male" in home.text
        assert "settings-voice-gender-female" in home.text

        assert client.put("/api/voice/preferences", json={"tts_voice": "male"}).status_code == 401
        _login_admin(client, vm)
        upd = client.put("/api/voice/preferences", json={"tts_voice": "male"})
        assert upd.status_code == 200
        assert upd.json()["tts_voice"] == "male"
        assert vm.voice_service.get_tts_sample_rate() == CLARVIA_SAMPLE_RATE

        speech_model: SpeechModel = vm.voice_service.speech
        monkeypatch.setattr(
            speech_model,
            "stream",
            lambda text, voice=None: iter([b"\x01\x00\x02\x00"]),
        )
        male_stream = client.post("/api/voice/tts/stream", json={"text": "Deneme", "voice": "male"})
        assert male_stream.status_code == 200
        assert male_stream.headers.get("x-audio-sample-rate") == str(CLARVIA_SAMPLE_RATE)

        speech_model.model_dir.mkdir(parents=True, exist_ok=True)
        (speech_model.model_dir / ".download-complete").touch()
        for f in TTS_MODEL_FILES:
            (speech_model.model_dir / f).write_bytes(b"ok")
        female_stream = client.post("/api/voice/tts/stream", json={"text": "Deneme", "voice": "female"})
        assert female_stream.status_code == 200
        assert female_stream.headers.get("x-audio-sample-rate") == str(TTS_SAMPLE_RATE)
    finally:
        vm.close()


