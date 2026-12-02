"""Unit tests never call paid/cloud providers or the user's running local model."""
import pytest
from models.ollama_model import OllamaModel
from models.provider_model import ProviderModel


@pytest.fixture(scope="session", autouse=True)
def isolate_model_network():
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("ISTANBULZEMIN_PDF_BACKEND", "native")
        mp.setenv("ISTANBULZEMIN_TEST_AUTH_COMPAT", "1")
        mp.setattr(OllamaModel, "is_available", lambda self: False)
        mp.setattr(ProviderModel, "call_gemini_api", lambda *a, **k: None)
        mp.setattr(ProviderModel, "call_ollama_api", lambda *a, **k: None)
        yield

