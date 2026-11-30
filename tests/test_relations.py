"""İstanbulzemin AI — Faz 7: Belgeler Arası İlişkisel Zekâ (Knowledge Graph) Testleri.

Kapsam:
1. Otomatik Proje ve Belge İlişkisi Çıkarımı (BELONGS_TO_PROJECT, ISSUED_BY)
2. Belgeler Arası Çapraz Bağımlılık ve Bağlantı (DEPENDS_ON, REFERENCES_CONTRACT)
3. Proje Ekosistemi ve Bilgi Grafı Keşfi (ProjectGraphNetwork)
4. Çapraz Teknik Parametre Uyuşmazlığı Denetimi (80 cm vs 65 cm fore kazık çapı)
5. Çapraz Tarih ve Kronoloji Tutarsızlığı Denetimi (Hakediş tarihi < Sözleşme tarihi)
6. FastAPI İlişki ve Tutarsızlık Uç Noktaları (/api/relations/project/... ve /api/relations/discrepancies/...)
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
    RelationType,
    SectionProfileCard,
    SecurityPolicy,
    StructuralElementType,
)
from services.relation_service import RelationService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _RelationsEnv(TypedDict):
    catalog: CatalogModel
    engine: EngineModel
    relation_service: RelationService
    doc1_id: int
    doc2_id: int
    doc3_id: int


@pytest.fixture
def relations_env() -> Iterator[_RelationsEnv]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_path = tmp_path / "test_relations.sqlite"
        allowed_root = tmp_path / "archive"
        allowed_root.mkdir()

        policy = SecurityPolicy(allowed_roots=[allowed_root])
        catalog = CatalogModel(db_path=db_path)
        ollama = OllamaModel()

        # Belge 1: Kadıköy Geoteknik Zemin Raporu (Proje: IZM-2024-101)
        p1 = allowed_root / "kadikoy_zemin_raporu.docx"
        p1.write_text("Kadıköy zemin raporu", encoding="utf-8")
        rec1 = FileInventoryRecord(
            path=str(p1),
            name="kadikoy_zemin_raporu.docx",
            extension=".docx",
            category=FileCategory.WORD,
            size_bytes=1500,
            sha256="sha_kadikoy_rel_1",
            modified_at="2026-03-01T10:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=5,
        )
        sec1 = DocumentSection(
            section_id="SEC-01",
            title="Zemin İncelemesi",
            level=1,
            element_type=StructuralElementType.HEADING,
            page_start=1,
            page_end=3,
            char_start=0,
            char_end=300,
            content="Kadıköy Projesi IZM-2024-101 sahasında zemin etüdü yapılmıştır. Taşıma gücü 220 kPa dir.",
            parent_section_id=None,
            section_path="1. Zemin İncelemesi",
        )
        chunks1 = [
            ExtractedChunk(
                chunk_index=0,
                text="Kadıköy Projesi IZM-2024-101 sahasında zemin etüdü yapılmıştır. Taşıma gücü 220 kPa dir.",
                char_start=0,
                char_end=95,
                page_number=1,
                section_title="Zemin İncelemesi",
                section_id="SEC-01",
            )
        ]
        doc1_id = catalog.upsert_document(
            record=rec1,
            chunks=chunks1,
            cells=[],
            embeddings=[ollama.embed_text(c.text) for c in chunks1],
            sections=[sec1],
        )

        card1_doc = DocumentProfileCard(
            doc_id=doc1_id,
            version_id=1,
            index_version_id=1,
            document_type="Geoteknik Rapor",
            subject="Kadıköy Zemin Etüdü",
            purpose="Temel parametreleri",
            scope="Kadıköy",
            overall_summary="Kadıköy sahasında zemin etüdü ve SPT analizleri.",
            key_entities=["İstanbul Zemin Ltd.", "Kadıköy Belediyesi"],
            related_project_codes=["IZM-2024-101"],
        )
        catalog.save_document_profile(card1_doc)

        card1_sec = SectionProfileCard(
            doc_id=doc1_id,
            version_id=1,
            index_version_id=1,
            section_db_id=1,
            section_id="SEC-01",
            section_title="Zemin İncelemesi",
            section_path="1. Zemin İncelemesi",
            page_start=1,
            page_end=3,
            char_start=0,
            char_end=300,
            summary="Kadıköy Projesi IZM-2024-101 sahasında taşıma gücü 220 kPa belirlendi.",
            key_concepts=["Taşıma Gücü", "SPT-N30"],
            key_amounts=["220 kPa"],
            key_dates=["2026-03-01"],
            source_chunk_ids=[1],
        )
        catalog.save_section_profile(card1_sec)

        # Belge 2: Kadıköy İksa ve Kazık Sözleşmesi (Aynı Proje: IZM-2024-101)
        p2 = allowed_root / "kadikoy_iksa_sozlesmesi.docx"
        p2.write_text("Kadıköy iksa sözleşmesi", encoding="utf-8")
        rec2 = FileInventoryRecord(
            path=str(p2),
            name="kadikoy_iksa_sozlesmesi.docx",
            extension=".docx",
            category=FileCategory.WORD,
            size_bytes=1800,
            sha256="sha_kadikoy_rel_2",
            modified_at="2026-03-05T12:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=6,
        )
        sec2 = DocumentSection(
            section_id="SEC-02",
            title="Madde 4 — Fore Kazık İmalat Şartları",
            level=1,
            element_type=StructuralElementType.CLAUSE,
            page_start=2,
            page_end=4,
            char_start=0,
            char_end=350,
            content="IZM-2024-101 Kadıköy Projesinde 80 cm çaplı fore kazık uygulanacaktır. Sözleşme bedeli 3.200.000 TL dir.",
            parent_section_id=None,
            section_path="Madde 4 — Fore Kazık İmalat Şartları",
        )
        chunks2 = [
            ExtractedChunk(
                chunk_index=0,
                text="IZM-2024-101 Kadıköy Projesinde 80 cm çaplı fore kazık uygulanacaktır. Sözleşme bedeli 3.200.000 TL dir.",
                char_start=0,
                char_end=105,
                page_number=2,
                section_title="Fore Kazık Şartları",
                section_id="SEC-02",
            )
        ]
        doc2_id = catalog.upsert_document(
            record=rec2,
            chunks=chunks2,
            cells=[],
            embeddings=[ollama.embed_text(c.text) for c in chunks2],
            sections=[sec2],
        )

        doc2_v = int(catalog.get_active_document_version(doc2_id)["id"])
        card2_doc = DocumentProfileCard(
            doc_id=doc2_id,
            version_id=doc2_v,
            index_version_id=1,
            document_type="İksa Sözleşmesi",
            subject="Kadıköy İksa ve Fore Kazık Sözleşmesi",
            purpose="Derin kazı iksa imalatı",
            scope="Kadıköy Projesi IZM-2024-101",
            overall_summary="80 cm çaplı fore kazık imalatı ve iksa sözleşmesi.",
            key_entities=["İstanbul Zemin Ltd.", "Yüklenici Yapı A.Ş."],
            related_project_codes=["IZM-2024-101"],
        )
        catalog.save_document_profile(card2_doc)

        card2_sec = SectionProfileCard(
            doc_id=doc2_id,
            version_id=doc2_v,
            index_version_id=1,
            section_db_id=2,
            section_id="SEC-02",
            section_title="Madde 4 — Fore Kazık İmalat Şartları",
            section_path="Madde 4 — Fore Kazık İmalat Şartları",
            page_start=2,
            page_end=4,
            char_start=0,
            char_end=350,
            summary="80 cm çaplı fore kazık imalatı ve 3.200.000 TL sözleşme bedeli.",
            key_concepts=["Fore Kazık", "İksa", "Bedel"],
            key_amounts=["3.200.000 TL", "80 cm çaplı"],
            key_dates=["2026-03-05"],
            source_chunk_ids=[2],
        )
        catalog.save_section_profile(card2_sec)

        # Belge 3: Kadıköy Saha İlerleme Raporu (Aynı Proje: IZM-2024-101, ANCAK tutarsız: 65 cm çap ve hatalı tarih 2026-02-15)
        p3 = allowed_root / "kadikoy_ilerleme_raporu.docx"
        p3.write_text("Kadıköy saha ilerleme raporu", encoding="utf-8")
        rec3 = FileInventoryRecord(
            path=str(p3),
            name="kadikoy_ilerleme_raporu.docx",
            extension=".docx",
            category=FileCategory.WORD,
            size_bytes=1100,
            sha256="sha_kadikoy_rel_3",
            modified_at="2026-03-10T14:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=3,
        )
        sec3 = DocumentSection(
            section_id="SEC-03",
            title="Saha İlerleme ve İmalat",
            level=1,
            element_type=StructuralElementType.HEADING,
            page_start=1,
            page_end=2,
            char_start=0,
            char_end=280,
            content="IZM-2024-101 sahasında 65 cm çaplı fore kazık delgisine başlandı.",
            parent_section_id=None,
            section_path="1. Saha İlerleme ve İmalat",
        )
        chunks3 = [
            ExtractedChunk(
                chunk_index=0,
                text="IZM-2024-101 sahasında 65 cm çaplı fore kazık delgisine başlandı.",
                char_start=0,
                char_end=68,
                page_number=1,
                section_title="Saha İlerleme",
                section_id="SEC-03",
            )
        ]
        doc3_id = catalog.upsert_document(
            record=rec3,
            chunks=chunks3,
            cells=[],
            embeddings=[ollama.embed_text(c.text) for c in chunks3],
            sections=[sec3],
        )
        doc3_v = int(catalog.get_active_document_version(doc3_id)["id"])

        card3_doc = DocumentProfileCard(
            doc_id=doc3_id,
            version_id=doc3_v,
            index_version_id=1,
            document_type="İlerleme Raporu",
            subject="Kadıköy İlerleme Raporu No 1",
            purpose="Aylık ilerleme kontrolü",
            scope="Kadıköy Projesi IZM-2024-101",
            overall_summary="65 cm çaplı fore kazık delgi başlangıcı.",
            key_entities=["İstanbul Zemin Ltd."],
            related_project_codes=["IZM-2024-101"],
        )
        catalog.save_document_profile(card3_doc)

        card3_sec = SectionProfileCard(
            doc_id=doc3_id,
            version_id=doc3_v,
            index_version_id=1,
            section_db_id=3,
            section_id="SEC-03",
            section_title="Saha İlerleme ve İmalat",
            section_path="1. Saha İlerleme ve İmalat",
            page_start=1,
            page_end=2,
            char_start=0,
            char_end=280,
            summary="Saha imalatında 65 cm çaplı fore kazık delgisine geçildi.",
            key_concepts=["Fore Kazık", "İlerleme"],
            key_amounts=["65 cm çaplı"],
            key_dates=["2026-02-15"],  # Sözleşme tarihi 2026-03-05'ten ÖNCE! (Kronoloji hatası)
            source_chunk_ids=[3],
        )
        catalog.save_section_profile(card3_sec)

        engine = EngineModel(
            db_path=db_path,
            security_policy=policy,
        )

        try:
            yield _RelationsEnv(
                catalog=catalog,
                engine=engine,
                relation_service=engine.relation_service,
                doc1_id=doc1_id,
                doc2_id=doc2_id,
                doc3_id=doc3_id,
            )
        finally:
            catalog.close()
            engine.catalog.close()


def test_faz7_01_extract_and_link_project_relations(relations_env):
    """Belgeden proje kodu ve varlık ilişkileri otomatik çıkarılır ve SQLite'a kaydedilir."""
    service: RelationService = relations_env["relation_service"]
    doc1_id = relations_env["doc1_id"]

    rels = service.extract_and_link_relations(doc1_id)

    assert len(rels) >= 2
    project_rel = next(r for r in rels if r.relation_type == RelationType.BELONGS_TO_PROJECT)
    assert project_rel.relation_key == "IZM-2024-101"
    assert project_rel.source_doc_id == doc1_id


def test_faz7_02_cross_document_dependency_linking(relations_env):
    """Aynı proje kodunu paylaşan iki belge arasında çapraz DEPENDS_ON bağı kurulur."""
    service: RelationService = relations_env["relation_service"]
    doc1_id = relations_env["doc1_id"]
    doc2_id = relations_env["doc2_id"]

    # Önce belge 1'i, sonra belge 2'yi işle
    service.extract_and_link_relations(doc1_id)
    rels2 = service.extract_and_link_relations(doc2_id)

    # Belge 2, belge 1 ile ortak IZM-2024-101 koduna sahip olduğu için cross link oluşmalı
    cross_link = next((r for r in rels2 if r.relation_type == RelationType.DEPENDS_ON), None)
    assert cross_link is not None
    assert cross_link.source_doc_id == doc2_id
    assert cross_link.target_doc_id == doc1_id
    assert cross_link.relation_key == "IZM-2024-101"


def test_faz7_03_get_project_ecosystem_network(relations_env):
    """Bir proje koduna bağlı tüm belgeler ve varlıklar eksiksiz bir ağ olarak toplanır."""
    service: RelationService = relations_env["relation_service"]
    doc1_id = relations_env["doc1_id"]
    doc2_id = relations_env["doc2_id"]
    doc3_id = relations_env["doc3_id"]

    service.extract_and_link_relations(doc1_id)
    service.extract_and_link_relations(doc2_id)
    service.extract_and_link_relations(doc3_id)

    network = service.get_project_ecosystem("IZM-2024-101")

    assert network.project_code == "IZM-2024-101"
    assert network.total_documents == 3
    doc_names = [d["file_name"] for d in network.documents]
    assert "kadikoy_zemin_raporu.docx" in doc_names
    assert "kadikoy_iksa_sozlesmesi.docx" in doc_names
    assert "kadikoy_ilerleme_raporu.docx" in doc_names


def test_faz7_04_detect_parameter_mismatch_discrepancy(relations_env):
    """Sözleşmedeki 80 cm çap ile rapordaki 65 cm çap çelişkisi CRITICAL olarak yakalanır."""
    service: RelationService = relations_env["relation_service"]
    doc1_id = relations_env["doc1_id"]
    doc2_id = relations_env["doc2_id"]
    doc3_id = relations_env["doc3_id"]

    service.extract_and_link_relations(doc1_id)
    service.extract_and_link_relations(doc2_id)
    service.extract_and_link_relations(doc3_id)

    discrepancies = service.detect_cross_document_discrepancies("IZM-2024-101")

    param_issue = next((d for d in discrepancies if d.issue_type == "PARAMETER_MISMATCH"), None)
    assert param_issue is not None
    assert param_issue.severity == "CRITICAL"
    assert param_issue.field_name == "fore_kazik_capi"
    assert ("80 cm" in param_issue.source_value or "80 cm" in param_issue.target_value)
    assert ("65 cm" in param_issue.source_value or "65 cm" in param_issue.target_value)


def test_faz7_05_detect_date_inconsistency_discrepancy(relations_env):
    """İlerleme raporunun sözleşme tarihinden önce olması kronolojik hata olarak yakalanır."""
    service: RelationService = relations_env["relation_service"]
    doc1_id = relations_env["doc1_id"]
    doc2_id = relations_env["doc2_id"]
    doc3_id = relations_env["doc3_id"]

    service.extract_and_link_relations(doc1_id)
    service.extract_and_link_relations(doc2_id)
    service.extract_and_link_relations(doc3_id)

    discrepancies = service.detect_cross_document_discrepancies("IZM-2024-101")

    date_issue = next((d for d in discrepancies if d.issue_type == "DATE_INCONSISTENCY"), None)
    assert date_issue is not None
    assert date_issue.severity == "CRITICAL"
    assert "Kronolojik hata" in date_issue.detail


def test_faz7_06_fastapi_relations_and_discrepancies_endpoints(relations_env):
    """FastAPI /api/relations/project/{code} ve /api/relations/discrepancies/{code} uç noktaları çalışır."""
    engine: EngineModel = relations_env["engine"]
    main_vm = MainViewModel(engine=engine)
    app = create_app(main_vm)
    client = TestClient(app)

    # Önce ilişkileri çıkar
    engine.link_document_relations(relations_env["doc1_id"])
    engine.link_document_relations(relations_env["doc2_id"])
    engine.link_document_relations(relations_env["doc3_id"])

    # 1. Proje Ekosistem Ağı
    resp1 = client.get("/api/relations/project/IZM-2024-101")
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert data1["project_code"] == "IZM-2024-101"
    assert data1["total_documents"] == 3

    # 2. Tutarsızlıklar Uç Noktası
    resp2 = client.get("/api/relations/discrepancies/IZM-2024-101")
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert isinstance(data2, list)
    assert len(data2) >= 1
    first_issue = data2[0]
    assert "issue_type" in first_issue
    assert "severity" in first_issue


def test_faz7_07_idempotent_linking_and_noise_code_filtering(relations_env):
    """Tekrarlanan ilişkilendirme kenar üretmez; tarih/formül/bozuk-font gürültüsü proje kodu sayılmaz."""
    service: RelationService = relations_env["relation_service"]
    doc1_id = relations_env["doc1_id"]

    # Gürültü filtreleme
    sample_text = (
        "Tarih: 2025-11-27, Excel formülü =D29-D33, D4-E5, G12-H16, ALLM-SAT1M, ALT-ARA, Madde-4. "
        "Gerçek kodlar: IZM-2024-101, SOZ-2024-55, SPT-N30, TEK-2025-B2."
    )
    extracted = service.extract_project_codes(sample_text)
    assert extracted == ["IZM-2024-101", "SOZ-2024-55", "SPT-N30", "TEK-2025-B2"]

    # Idempotency: aynı belgeyi iki kez bağlamak satır sayısını artırmaz
    first = service.extract_and_link_relations(doc1_id)
    second = service.extract_and_link_relations(doc1_id)
    assert len(first) == len(second)
    eco = service.get_project_ecosystem("IZM-2024-101")
    assert len(eco.entities) == len({(e["name"], e["type"], e["doc_id"]) for e in eco.entities})


def test_faz7_08_turkish_dates_and_budget_exceeded_discrepancy(tmp_path):
    """DD.MM.YYYY Türkçe tarih sırası ve sözleşme tavanını aşan hakediş tutarı CRITICAL yakalanır."""
    archive = tmp_path / "archive"
    archive.mkdir()
    db_path = tmp_path / "faz7_tr.db"
    catalog = CatalogModel(db_path=db_path)
    try:
        # Sözleşme: 05.03.2026, bedel 3.200.000 TL
        p1 = archive / "sozlesme.docx"
        p1.write_text("x", encoding="utf-8")
        d1 = catalog.upsert_document(
            FileInventoryRecord(
                path=str(p1), name="sozlesme.docx", extension=".docx", category=FileCategory.WORD,
                size_bytes=100, sha256="s1", modified_at="2026-03-05",
                health_status=FileHealthStatus.HEALTHY, confidentiality=ConfidentialityLevel.INTERNAL,
            ),
            chunks=[ExtractedChunk(chunk_index=0, text="Proje SOZ-2026-10 sözleşmesi", char_start=0, char_end=30, page_number=1, section_id="S1", section_title="S1")],
            cells=[], embeddings=[],
            sections=[DocumentSection(section_id="S1", title="S1", level=1, element_type=StructuralElementType.HEADING, page_start=1, page_end=1, char_start=0, char_end=30, content="Proje SOZ-2026-10", parent_section_id=None, section_path="S1")],
        )
        catalog.save_document_profile(DocumentProfileCard(
            doc_id=d1, version_id=1, index_version_id=1, document_type="İksa Sözleşmesi",
            subject="Sözleşme", purpose="İksa", scope="SOZ-2026-10", overall_summary="Sözleşme",
            related_project_codes=["SOZ-2026-10"],
        ))
        catalog.save_section_profile(SectionProfileCard(
            doc_id=d1, version_id=1, index_version_id=1, section_db_id=1, section_id="S1",
            section_title="Bedel", section_path="Bedel", page_start=1, page_end=1, char_start=0, char_end=30,
            summary="Sözleşme bedeli 3.200.000 TL", key_amounts=["3.200.000 TL"], key_dates=["05.03.2026"],
        ))

        # Hakediş: 20.01.2026 (sözleşmeden ÖNCE — string karşılaştırmasında '20.01.2026' > '05.03.2026' olduğundan eski kod kaçırırdı!)
        # ve tutar 3.850.000,50 TL (sözleşme tavanını aşıyor!)
        p2 = archive / "hakedis.docx"
        p2.write_text("y", encoding="utf-8")
        d2 = catalog.upsert_document(
            FileInventoryRecord(
                path=str(p2), name="hakedis.docx", extension=".docx", category=FileCategory.WORD,
                size_bytes=100, sha256="s2", modified_at="2026-01-20",
                health_status=FileHealthStatus.HEALTHY, confidentiality=ConfidentialityLevel.INTERNAL,
            ),
            chunks=[ExtractedChunk(chunk_index=0, text="Proje SOZ-2026-10 hakediş", char_start=0, char_end=30, page_number=1, section_id="S2", section_title="S2")],
            cells=[], embeddings=[],
            sections=[DocumentSection(section_id="S2", title="S2", level=1, element_type=StructuralElementType.HEADING, page_start=1, page_end=1, char_start=0, char_end=30, content="Proje SOZ-2026-10", parent_section_id=None, section_path="S2")],
        )
        d2_v = int(catalog.get_active_document_version(d2)["id"])
        catalog.save_document_profile(DocumentProfileCard(
            doc_id=d2, version_id=d2_v, index_version_id=1, document_type="Hakediş Raporu",
            subject="Hakediş", purpose="Ödeme", scope="SOZ-2026-10", overall_summary="Hakediş",
            related_project_codes=["SOZ-2026-10"],
        ))
        catalog.save_section_profile(SectionProfileCard(
            doc_id=d2, version_id=d2_v, index_version_id=1, section_db_id=2, section_id="S2",
            section_title="Tutar", section_path="Tutar", page_start=1, page_end=1, char_start=0, char_end=30,
            summary="Hakediş tutarı 3.850.000,50 TL", key_amounts=["3.850.000,50 TL"], key_dates=["20.01.2026"],
        ))

        rel_service = RelationService(catalog)
        rel_service.link_all_documents()
        discrepancies = rel_service.detect_cross_document_discrepancies("SOZ-2026-10")
        issue_types = {d.issue_type for d in discrepancies}
        assert "DATE_INCONSISTENCY" in issue_types
        assert "AMOUNT_MISMATCH" in issue_types
    finally:
        catalog.close()


def test_faz7_09_entity_relation_research_integrates_graph(relations_env):
    """Research Agent ENTITY_RELATION stratejisi bilgi grafını ve tutarsızlık uyarılarını kullanır."""
    engine: EngineModel = relations_env["engine"]
    engine.link_all_relations()

    res = engine.plan_and_research("IZM-2024-101 için ilişkili belgeler nelerdir?")
    assert "kadikoy_zemin_raporu.docx" in res.final_synthesis
    assert "kadikoy_iksa_sozlesmesi.docx" in res.final_synthesis
    assert "kadikoy_ilerleme_raporu.docx" in res.final_synthesis
    assert "PARAMETER_MISMATCH" in res.final_synthesis
    assert "DATE_INCONSISTENCY" in res.final_synthesis

