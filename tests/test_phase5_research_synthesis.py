"""İstanbulzemin AI — Faz 5 Sentez, Gizlilik İzolasyonu ve Grounded Abstention Testleri."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from models.engine_model import EngineModel
from models.provider_model import ProviderModel
from models.schemas import ConfidentialityLevel, ResearchStrategy, SecurityPolicy
from services.vector_store_service import VectorStoreService


@pytest.fixture
def faz5_engine(tmp_path: Path) -> Iterator[EngineModel]:
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "kadikoy_zemin.md").write_text(
        "# Kadıköy Sondaj Raporu\n\n## Taşıma Gücü\n"
        "IZM-2024-101 sahasında taşıma gücü 220 kPa ve yeraltı su seviyesi 3.5 m ölçülmüştür.\n",
        encoding="utf-8",
    )
    (archive / "besiktas_iksa.md").write_text(
        "# Beşiktaş İksa Sözleşmesi\n\n## Fore Kazık\n"
        "IZM-2024-205 kapsamında 80 cm çaplı fore kazık imalat bedeli 2.450.000 TL dir.\n",
        encoding="utf-8",
    )
    (archive / "personel_bordro_2025.md").write_text(
        "# 2025 Personel Bordro Özeti\n\n## Gizli Özlük\n"
        "Mühendis net maaş ödemeleri gizlidir.\n",
        encoding="utf-8",
    )
    policy = SecurityPolicy(allowed_roots=[archive], allow_cloud_for_internal=True)
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "faz5.db",
        use_structural_chunking=True,
        build_hierarchical_profiles=True,
    )
    engine.scan_and_index([archive])
    yield engine
    engine.close()


def test_provider_ollama_think_false_and_localhost_guard(monkeypatch):
    with pytest.raises(ValueError, match="localhost"):
        ProviderModel(SecurityPolicy(), ollama_base_url="https://remote.example:11434")

    with pytest.raises(ValueError, match="bulut"):
        ProviderModel(SecurityPolicy(), ollama_model="qwen3-cloud")

    captured: dict = {}

    def fake_post(url, json=None, timeout=None, trust_env=None):
        captured["url"] = url
        captured["json"] = json
        captured["trust_env"] = trust_env
        req = httpx.Request("POST", url)
        return httpx.Response(200, request=req, json={"response": "Yerel sentez cevabı"})

    monkeypatch.setattr("httpx.post", fake_post)
    provider = ProviderModel(SecurityPolicy())
    out = provider._post_ollama_generate("Test sorusu")

    assert out == "Yerel sentez cevabı"
    assert captured["url"].startswith("http://127.0.0.1:11434/api/generate")
    assert captured["json"]["think"] is False
    assert captured["json"]["stream"] is False
    assert captured["trust_env"] is False


def test_research_agent_uses_provider_synthesis_and_respects_budget(faz5_engine: EngineModel):
    prompts_seen: list[str] = []

    def fake_ollama(prompt: str) -> str:
        prompts_seen.append(prompt)
        return "Kadıköy sahasında taşıma gücü 220 kPa olarak belirlenmiştir [kadikoy_zemin.md]."

    faz5_engine.provider.call_ollama_api = MagicMock(side_effect=fake_ollama)

    res = faz5_engine.plan_and_research("Taşıma gücü şartları nedir?", max_steps=5)
    assert res.strategy == ResearchStrategy.SECTION_DEEP_READ
    assert "220 kPa" in res.final_synthesis
    assert len(prompts_seen) == 1
    assert "<untrusted_document_content" in prompts_seen[0]
    assert res.total_steps <= 5
    assert not res.is_budget_exceeded

    # Budget = 1 on SECTION_DEEP_READ must not exceed max_steps=1
    res_tight = faz5_engine.plan_and_research("Taşıma gücü nedir?", max_steps=1)
    assert res_tight.total_steps == 1
    assert not res_tight.is_budget_exceeded


def test_research_agent_confidential_and_pii_never_call_cloud(faz5_engine: EngineModel):
    faz5_engine.provider.gemini_api_key = "test-gemini-key"
    faz5_engine.provider.call_gemini_api = MagicMock(side_effect=AssertionError("Bulut çağrısı yasak!"))
    faz5_engine.provider.call_ollama_api = MagicMock(return_value="Yerel model gizli yanıtı.")

    # Confidential doc via bordro keyword in query + CONFIDENTIAL document
    res1 = faz5_engine.plan_and_research("2025 bordro özlük bilgileri nedir?", max_steps=5)
    assert res1.plan.confidentiality == ConfidentialityLevel.CONFIDENTIAL
    assert "local_qwen3" in res1.final_synthesis
    faz5_engine.provider.call_gemini_api.assert_not_called()

    # Valid TC Kimlik PII in query
    res2 = faz5_engine.plan_and_research("TC 10758432640 taşıma gücü bilgisi nedir?", max_steps=5)
    assert res2.plan.confidentiality == ConfidentialityLevel.CONFIDENTIAL
    assert "local_qwen3" in res2.final_synthesis
    faz5_engine.provider.call_gemini_api.assert_not_called()


def test_research_agent_abstains_on_ungrounded_dense_qdrant_hits(faz5_engine: EngineModel, monkeypatch):
    # Simulate dense 768-dim Qdrant returning low-similarity unrelated hit
    from services.retrieval_service import MultiLevelSearchResult

    vs: VectorStoreService = faz5_engine.vector_store
    monkeypatch.setattr(vs, "collection_dim", lambda: 768)
    fake_hit = MultiLevelSearchResult(
        level=3,
        doc_id=1,
        score=0.024,
        title="[Orijinal Parça] kadikoy_zemin.md #1",
        content="Alakasız zemin metni.",
        file_path=str(faz5_engine.security_policy.allowed_roots[0] / "kadikoy_zemin.md"),
        file_name="kadikoy_zemin.md",
        chunk_id=1,
        page_number=1,
        metadata={"vector_score": 0.24, "fts_matched": False, "vector_source": "qdrant"},
    )
    faz5_engine.retrieval_service.search_multi_level = MagicMock(return_value=[fake_hit])
    faz5_engine.provider.call_ollama_api = MagicMock(side_effect=AssertionError("Kanıtsız sorguda model çağrılmamalı!"))

    res = faz5_engine.plan_and_research("mars koloni sondaj ihalesi XZQ-999", max_steps=5)
    assert len(res.unresolved_questions) > 0
    assert "doğrulanabilir" in res.final_synthesis
    faz5_engine.provider.call_ollama_api.assert_not_called()


def test_research_agent_offline_fallback_remains_honest_and_deterministic(faz5_engine: EngineModel):
    # Under conftest.py, call_ollama_api returns None -> deterministic extractive output
    res_compare = faz5_engine.plan_and_research("İki sözleşmeyi karşılaştır", max_steps=4)
    assert res_compare.strategy == ResearchStrategy.MULTI_DOCUMENT_COMPARE
    assert "| Konu | Belge A (" in res_compare.final_synthesis
    assert "| Fark | Kaynak | Doğrulama durumu |" in res_compare.final_synthesis
    assert res_compare.total_steps <= 4
    assert not res_compare.is_budget_exceeded
