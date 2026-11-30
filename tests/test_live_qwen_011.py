"""011 canlı Qwen kabul testleri.

Varsayılan pytest koşumunda atlanır. Gerçek yerel modelle çalıştırmak için:

    $env:IZ_RUN_LIVE_QWEN = "1"
    .\\.venv\\Scripts\\python.exe -m pytest tests/test_live_qwen_011.py -q -s

Testler geçici SQLite/Qdrant katalogları ve sentetik belgeler kullanır; canlı
`work/` dizinine veya gerçek arşive dokunmaz.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import pytest
from fastapi.testclient import TestClient

from models.provider_model import ProviderModel
from models.schemas import FileCategory
from services.web_search_service import WebSearchService
from tests.test_multi_person_profile_010 import (
    _build_temp_app,
    _extract_done_payload,
    _seed_text_doc,
)

pytestmark = pytest.mark.skipif(
    os.getenv("IZ_RUN_LIVE_QWEN", "").strip() != "1",
    reason="Canlı Qwen testi yalnız IZ_RUN_LIVE_QWEN=1 iken çalışır.",
)

LIVE_MODEL = os.getenv("IZ_LIVE_QWEN_MODEL", "qwen3.5:4b")


class _FakePublicWeb(WebSearchService):
    """Canlı model + kontrollü kamusal web yanıtı; dış ağ isteği yapmaz."""

    def __init__(self, items_by_query: dict[str, list[dict[str, Any]]]) -> None:
        super().__init__()
        self.items_by_query = items_by_query
        self.calls: list[list[str]] = []

    def search_and_extract_with_status(
        self,
        queries: Sequence[str] | list[str],
        max_results_per_query: int = 4,
        fetch_top_pages: int = 2,
    ) -> dict[str, Any]:
        self.calls.append(list(queries))
        joined = " ".join(queries).lower()
        for key, items in self.items_by_query.items():
            if key.lower() in joined:
                return {"status": "ok" if items else "not_found", "items": list(items), "error": ""}
        return {"status": "not_found", "items": [], "error": ""}


def _build_live_app(tmp_path: Path, db_name: str) -> tuple[TestClient, Any, Any]:
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name=db_name)
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="konya_karapinar_etut.txt",
        pages=[(
            1,
            "KONYA KARAPINAR JEOTEKNİK ETÜT RAPORU\n"
            "Saha: Konya Karapınar ilçesi, 3. etap yol güzergâhı.\n"
            "Ortalama SPT darbe sayısı: N = 27.\n"
            "Yeraltı suyu seviyesi: 6,5 m.\n",
        )],
        sha_tag="sha-live-konya-etut",
        category=FileCategory.TEXT,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="konya_karapinar_lab.txt",
        pages=[(
            1,
            "KONYA KARAPINAR LABORATUVAR SONUÇLARI\n"
            "Şişme potansiyeli: orta.\n"
            "Serbest basınç dayanımı: 185 kPa.\n",
        )],
        sha_tag="sha-live-konya-lab",
        category=FileCategory.TEXT,
    )

    asst = main_vm.query_vm.assistant_service
    asst.clock_provider = lambda tz=None: datetime(2026, 11, 26, 9, 42, 0, tzinfo=timezone.utc)
    provider = ProviderModel(
        security_policy=main_vm.security_policy,
        ollama_base_url=os.getenv("ISTANBULZEMIN_OLLAMA_URL", "http://127.0.0.1:11434"),
        ollama_model=LIVE_MODEL,
        ollama_timeout_sec=240.0,
    )
    provider.think_enabled = False
    main_vm.engine.provider = provider
    return client, main_vm, catalog


def _stream(client: TestClient, question: str, *, allow_web_search: bool) -> dict[str, Any]:
    resp = client.post(
        "/api/assistant/stream",
        json={
            "question": question,
            "session_id": None,
            "allow_web_search": allow_web_search,
            "allow_archive_search": True,
            "think_mode": False,
        },
    )
    assert resp.status_code == 200, resp.text
    return _extract_done_payload(resp.text)


def test_live_qwen_novel_archive_question(tmp_path: Path) -> None:
    """Görev örneklerinde olmayan bir konuda model arşiv aracını kendisi seçer ve kanıtlı yanıt verir."""
    client, _main_vm, _catalog = _build_live_app(tmp_path, "live_novel_011.db")
    done = _stream(
        client,
        "Konya Karapınar sahasındaki jeoteknik etütte ortalama SPT darbe sayısı kaçtır?",
        allow_web_search=False,
    )
    plan = done["coverage"]["execution_plan"]
    print("\nLIVE_NOVEL_TRACE=" + json.dumps({
        "status": done["status"],
        "answer": done["answer_text"],
        "execution_plan": plan,
        "citations": done.get("citations"),
    }, ensure_ascii=True))
    assert done["status"] == "completed"
    assert done["coverage"]["verified"] is True
    assert "search_archive" in plan["executed_tools"]
    assert plan["web_status"] == "not_called"
    assert "27" in done["answer_text"]


def test_live_qwen_multi_target_clock_and_archive(tmp_path: Path) -> None:
    """Saat + arşiv hedefi aynı turda istenirse model iki aracı da seçer; iki hedef de doğrulanır."""
    client, _main_vm, _catalog = _build_live_app(tmp_path, "live_multi_011.db")
    done = _stream(
        client,
        "İzmir'de şu an saat kaç ve Konya Karapınar sahasındaki ortalama SPT darbe sayısı kaçtır?",
        allow_web_search=False,
    )
    plan = done["coverage"]["execution_plan"]
    print("\nLIVE_MULTI_TRACE=" + json.dumps({
        "status": done["status"],
        "answer": done["answer_text"],
        "execution_plan": plan,
        "citations": done.get("citations"),
    }, ensure_ascii=True))
    assert done["status"] == "completed"
    assert done["coverage"]["verified"] is True
    assert "get_current_time" in plan["executed_tools"]
    assert "search_archive" in plan["executed_tools"]
    assert "12:42" in done["answer_text"]
    assert "27" in done["answer_text"]


def test_live_qwen_clock_plus_public_museum_with_controlled_web(tmp_path: Path) -> None:
    """Saat + kamusal yer hedefi; model iki ayrı JSON nesnesi döndürse de iki eylem de yürütülür."""
    client, main_vm, _catalog = _build_live_app(tmp_path, "live_clock_museum_011.db")
    web = _FakePublicWeb({
        "bursa": [
            {
                "title": "Bursa Çınar Müzesi — Kültür Portalı",
                "url": "https://kultur.example.org/bursa-cinar-muzesi",
                "snippet": "Bursa Çınar Müzesi, Bursa'nın Osmangazi ilçesinde yer alır.",
                "excerpt": "Osmangazi ilçesinde bulunan müze 1981 yılında açılmıştır.",
                "accessed_at": "2026-11-26T12:00:00Z",
            }
        ]
    })
    main_vm.query_vm.assistant_service.web_search = web
    done = _stream(
        client,
        "İstanbul'da şu an saat kaç ve Bursa Çınar Müzesi nerede?",
        allow_web_search=True,
    )
    plan = done["coverage"]["execution_plan"]
    print("\nLIVE_CLOCK_MUSEUM_TRACE=" + json.dumps({
        "status": done["status"],
        "answer": done["answer_text"],
        "execution_plan": plan,
        "web_calls": web.calls,
        "citations": done.get("citations"),
    }, ensure_ascii=True))
    assert done["status"] == "completed"
    assert done["coverage"]["verified"] is True
    assert "get_current_time" in plan["executed_tools"]
    assert "web_search" in plan["executed_tools"]
    assert "12:42" in done["answer_text"]
    assert "Osmangazi" in done["answer_text"]
