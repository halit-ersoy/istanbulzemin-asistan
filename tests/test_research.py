"""İstanbulzemin AI — Faz 5: Akıllı Araştırma ve Soru Yönlendirme Motoru (Research Agent) Testleri.

Kapsam:
1. Soru Tipi Sınıflandırması (EXACT_DOCUMENT, DOCUMENT_SUMMARY, MULTI_DOCUMENT_COMPARE,
   STRUCTURED_ANALYTICS, ENTITY_RELATION, SECTION_DEEP_READ)
2. Tireli Kod ve Varlık Çıkarımı (IZM-2024-101, Ahmet vb.)
3. Gizlilik ve Güvenlik Filtresi (Maaş/Bordro -> CONFIDENTIAL)
4. Sınırlandırılmış Planlama (max_steps ve adım sınırları)
5. Kesin Belge Yürütme ve Doğrulama
6. Çoklu Belge Karşılaştırma Matrisi
7. Tam Belge Özeti ve Hiyerarşik Sentez
8. Eksik Veri ve Şeffaf Belirsizlik (Abstention)
9. FastAPI /api/research Uç Noktası
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Iterator, TypedDict

import pytest
from fastapi.testclient import TestClient

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.schemas import (
    ConfidentialityLevel,
    DocumentProfileCard,
    DocumentSection,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    ResearchStrategy,
    SectionProfileCard,
    SecurityPolicy,
    StructuralElementType,
)
from services.query_planner_service import QueryPlannerService
from services.research_service import ResearchService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _ResearchEnv(TypedDict):
    planner: QueryPlannerService
    engine: EngineModel
    research: ResearchService
    catalog: CatalogModel
    doc1_id: int
    doc2_id: int


@pytest.fixture
def research_env() -> Iterator[_ResearchEnv]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_path = tmp_path / "test_research.sqlite"
        allowed_root = tmp_path / "archive"
        allowed_root.mkdir()

        policy = SecurityPolicy(allowed_roots=[allowed_root])
        catalog = CatalogModel(db_path=db_path)
        ollama = OllamaModel()

        # Belge 1: Geoteknik Sondaj Raporu
        p1 = allowed_root / "kadikoy_zemin_raporu.docx"
        p1.write_text("Kadıköy zemin raporu", encoding="utf-8")
        rec1 = FileInventoryRecord(
            path=str(p1),
            name="kadikoy_zemin_raporu.docx",
            extension=".docx",
            category=FileCategory.WORD,
            size_bytes=1200,
            sha256="sha_kadikoy_1",
            modified_at="2026-03-01T10:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=6,
        )
        sec1 = DocumentSection(
            section_id="SEC-KADIKOY-1",
            title="Sondaj ve Zemin Parametreleri",
            level=1,
            element_type=StructuralElementType.HEADING,
            page_start=1,
            page_end=3,
            char_start=0,
            char_end=400,
            content="Kadıköy Projesi IZM-2024-101 sahasında zemin etüdü yapıldı. Taşıma gücü 220 kPa, su seviyesi 3.5m dir.",
            parent_section_id=None,
            section_path="1. Sondaj ve Zemin Parametreleri",
        )
        chunks1 = [
            ExtractedChunk(
                chunk_index=0,
                text="Kadıköy Projesi IZM-2024-101 sahasında zemin etüdü yapıldı. Taşıma gücü 220 kPa tespit edildi.",
                char_start=0,
                char_end=100,
                page_number=1,
                section_title="Sondaj Parametreleri",
                section_id="SEC-KADIKOY-1",
            )
        ]
        embs1 = [ollama.embed_text(c.text) for c in chunks1]
        doc1_id = catalog.upsert_document(record=rec1, chunks=chunks1, cells=[], embeddings=embs1, sections=[sec1])

        card1_sec = SectionProfileCard(
            doc_id=doc1_id,
            version_id=1,
            index_version_id=1,
            section_db_id=1,
            section_id="SEC-KADIKOY-1",
            section_title="Sondaj ve Zemin Parametreleri",
            section_path="1. Sondaj ve Zemin Parametreleri",
            page_start=1,
            page_end=3,
            char_start=0,
            char_end=400,
            summary="Kadıköy sahasında taşıma gücü 220 kPa ve su seviyesi 3.5 metre tespit edildi.",
            key_concepts=["Taşıma Gücü", "Sondaj", "Su Seviyesi"],
            key_amounts=["220 kPa", "3.5 m"],
            key_dates=["2026-03-01"],
            exceptions_and_notes=[],
            source_chunk_ids=[1],
        )
        catalog.save_section_profile(card1_sec, embedding=ollama.embed_text(card1_sec.summary))

        card1_doc = DocumentProfileCard(
            doc_id=doc1_id,
            version_id=1,
            index_version_id=1,
            document_type="Geoteknik Rapor",
            subject="Kadıköy Zemin Araştırma Raporu",
            purpose="Zemin parametrelerinin belirlenmesi",
            scope="Kadıköy Projesi IZM-2024-101",
            overall_summary="Kadıköy sahası 5 sondajla incelendi, taşıma gücü 220 kPa bulundu.",
            key_entities=["Kadıköy Projesi", "İstanbul Zemin Ltd."],
            related_project_codes=["IZM-2024-101"],
            section_map=[{"section_id": "SEC-KADIKOY-1", "title": "Sondaj Parametreleri"}],
            section_profile_ids=[1],
        )
        catalog.save_document_profile(card1_doc, embedding=ollama.embed_text(card1_doc.overall_summary))

        # Belge 2: Beşiktaş İksa Sözleşmesi
        p2 = allowed_root / "besiktas_iksa_sozlesmesi.docx"
        p2.write_text("Beşiktaş iksa sözleşmesi", encoding="utf-8")
        rec2 = FileInventoryRecord(
            path=str(p2),
            name="besiktas_iksa_sozlesmesi.docx",
            extension=".docx",
            category=FileCategory.WORD,
            size_bytes=900,
            sha256="sha_besiktas_2",
            modified_at="2026-03-05T12:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=4,
        )
        sec2 = DocumentSection(
            section_id="SEC-BESIKTAS-1",
            title="Madde 5 — Fore Kazık İmalat Şartları",
            level=1,
            element_type=StructuralElementType.CLAUSE,
            page_start=2,
            page_end=3,
            char_start=0,
            char_end=350,
            content="Beşiktaş Projesi IZM-2024-205 kapsamında 80 cm çaplı fore kazık yapılacaktır. Sözleşme bedeli 2.450.000 TL dir.",
            parent_section_id=None,
            section_path="Madde 5 — Fore Kazık İmalat Şartları",
        )
        chunks2 = [
            ExtractedChunk(
                chunk_index=0,
                text="Beşiktaş Projesi IZM-2024-205 sahasında 80 cm çaplı fore kazık yapılacak. Sözleşme bedeli 2.450.000 TL dir.",
                char_start=0,
                char_end=110,
                page_number=2,
                section_title="Madde 5 — Fore Kazık İmalat Şartları",
                section_id="SEC-BESIKTAS-1",
            )
        ]
        embs2 = [ollama.embed_text(c.text) for c in chunks2]
        doc2_id = catalog.upsert_document(record=rec2, chunks=chunks2, cells=[], embeddings=embs2, sections=[sec2])

        doc2_v = int(catalog.get_active_document_version(doc2_id)["id"])
        card2_sec = SectionProfileCard(
            doc_id=doc2_id,
            version_id=doc2_v,
            index_version_id=1,
            section_db_id=2,
            section_id="SEC-BESIKTAS-1",
            section_title="Madde 5 — Fore Kazık İmalat Şartları",
            section_path="Madde 5 — Fore Kazık İmalat Şartları",
            page_start=2,
            page_end=3,
            char_start=0,
            char_end=350,
            summary="80 cm çaplı fore kazık imalatı ve 2.450.000 TL sözleşme bedeli.",
            key_concepts=["Fore Kazık", "İksa", "Bedel"],
            key_amounts=["2.450.000 TL", "80 cm"],
            key_dates=["45 gün"],
            exceptions_and_notes=[],
            source_chunk_ids=[2],
        )
        catalog.save_section_profile(card2_sec, embedding=ollama.embed_text(card2_sec.summary))

        card2_doc = DocumentProfileCard(
            doc_id=doc2_id,
            version_id=doc2_v,
            index_version_id=1,
            document_type="İksa Sözleşmesi",
            subject="Beşiktaş İksa ve Kazık Sözleşmesi",
            purpose="Derin kazı güvenliği",
            scope="Beşiktaş Projesi IZM-2024-205",
            overall_summary="Beşiktaş projesinde 80 cm fore kazık imalatı ve 2.450.000 TL sözleşme.",
            key_entities=["Beşiktaş Projesi", "İstanbul Zemin Ltd."],
            related_project_codes=["IZM-2024-205"],
            section_map=[{"section_id": "SEC-BESIKTAS-1", "title": "Fore Kazık Şartları"}],
            section_profile_ids=[2],
        )
        catalog.save_document_profile(card2_doc, embedding=ollama.embed_text(card2_doc.overall_summary))

        engine = EngineModel(
            db_path=db_path,
            security_policy=policy,
            use_structural_chunking=True,
            build_hierarchical_profiles=True,
        )

        try:
            yield _ResearchEnv(
                planner=QueryPlannerService(security_policy=policy),
                engine=engine,
                research=engine.research_service,
                catalog=catalog,
                doc1_id=doc1_id,
                doc2_id=doc2_id,
            )
        finally:
            catalog.close()
            engine.catalog.close()


def test_faz5_01_planner_classifies_exact_document(research_env):
    """'IZM-2024-101 sözleşmesini bul' sorusu EXACT_DOCUMENT olarak planlanır."""
    planner: QueryPlannerService = research_env["planner"]

    plan = planner.plan_query("IZM-2024-101 sözleşmesini bul")

    assert plan.strategy == ResearchStrategy.EXACT_DOCUMENT
    assert "IZM-2024-101" in plan.target_documents
    assert len(plan.steps) > 0
    assert not plan.requires_math


def test_faz5_02_planner_classifies_document_summary(research_env):
    """'Kadıköy raporunun tamamını özetle' sorusu DOCUMENT_SUMMARY olarak planlanır."""
    planner: QueryPlannerService = research_env["planner"]

    plan = planner.plan_query("Kadıköy raporunun tamamını özetle")

    assert plan.strategy == ResearchStrategy.DOCUMENT_SUMMARY
    assert len(plan.steps) >= 3


def test_faz5_03_planner_classifies_multi_doc_compare(research_env):
    """'İki sözleşmeyi karşılaştır' sorusu MULTI_DOCUMENT_COMPARE olarak planlanır."""
    planner: QueryPlannerService = research_env["planner"]

    plan = planner.plan_query("İki sözleşmeyi karşılaştır ve farkları neler")

    assert plan.strategy == ResearchStrategy.MULTI_DOCUMENT_COMPARE
    assert len(plan.steps) >= 2


def test_faz5_04_planner_classifies_structured_analytics_and_confidentiality(research_env):
    """'2024 toplam maaş ne kadar?' sorusu STRUCTURED_ANALYTICS ve CONFIDENTIAL olarak planlanır."""
    planner: QueryPlannerService = research_env["planner"]

    plan = planner.plan_query("2024 toplam personel maaşları ne kadar?")

    assert plan.strategy == ResearchStrategy.STRUCTURED_ANALYTICS
    assert plan.requires_math is True
    assert plan.confidentiality == ConfidentialityLevel.CONFIDENTIAL


def test_faz5_05_planner_classifies_entity_relation(research_env):
    """'Ahmet'in çalıştığı projeler neler?' sorusu ENTITY_RELATION olarak planlanır."""
    planner: QueryPlannerService = research_env["planner"]

    plan = planner.plan_query("Ahmet'in çalıştığı projeler nelerdir?")

    assert plan.strategy == ResearchStrategy.ENTITY_RELATION
    assert "Ahmetin" in plan.target_entities or "Ahmet" in plan.target_entities


def test_faz5_06_research_agent_exact_document_execution(research_env):
    """Kesin belge araması hedef dosyayı, ID'sini ve bölüm sayısını eksiksiz döner."""
    engine: EngineModel = research_env["engine"]

    result = engine.plan_and_research("IZM-2024-101 sözleşmesini bul")

    assert result.strategy == ResearchStrategy.EXACT_DOCUMENT
    assert len(result.steps_executed) >= 2
    assert len(result.sources_cited) >= 1
    assert "kadikoy_zemin_raporu.docx" in result.final_synthesis
    assert not result.is_budget_exceeded


def test_faz5_07_research_agent_multi_document_comparison(research_env):
    """İki belge karşılaştırması tablo matrisi ve her iki belgeyi içeren kanıtlar üretir."""
    engine: EngineModel = research_env["engine"]

    result = engine.plan_and_research("İki sözleşmeyi karşılaştır")

    assert result.strategy == ResearchStrategy.MULTI_DOCUMENT_COMPARE
    assert len(result.sources_cited) >= 2
    assert "Karşılaştırma Raporu" in result.final_synthesis
    assert "| Konu | Belge A (" in result.final_synthesis
    assert "| Fark | Kaynak | Doğrulama durumu |" in result.final_synthesis


def test_faz5_08_research_agent_bounded_budget_enforced(research_env):
    """Araştırma adımları max_steps sınırını asla aşmaz."""
    engine: EngineModel = research_env["engine"]

    result = engine.plan_and_research("Kadıköy zemin parametreleri nedir", max_steps=2)

    assert result.total_steps <= 2
    assert not result.is_budget_exceeded


def test_faz5_09_research_agent_abstains_on_missing_data(research_env):
    """Arşivde olmayan belge sorulduğunda halüsinasyon üretilmez, açık belirsizlik belirtilir."""
    engine: EngineModel = research_env["engine"]

    result = engine.plan_and_research("XYZ-999 sözleşmesini bul")

    assert result.strategy == ResearchStrategy.EXACT_DOCUMENT
    assert len(result.unresolved_questions) > 0
    assert "XYZ-999" in result.unresolved_questions[0]
    assert "tespit edilemedi" in result.final_synthesis or "bulunamadı" in result.final_synthesis


def test_faz5_10_fastapi_research_endpoint(research_env):
    """FastAPI /api/research uç noktası plan, adım sonuçları ve sentezi içeren JSON döner."""
    engine: EngineModel = research_env["engine"]
    main_vm = MainViewModel(engine=engine)
    app = create_app(main_vm)
    client = TestClient(app)

    response = client.post(
        "/api/research",
        json={"query": "Fore kazık şartları nelerdir?", "max_steps": 3},
    )

    assert response.status_code == 200
    data = response.json()
    assert "query" in data
    assert "strategy" in data
    assert "steps_executed" in data
    assert "final_synthesis" in data
    assert "execution_time_ms" in data
    assert len(data["steps_executed"]) > 0
