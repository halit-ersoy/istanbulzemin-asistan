"""İstanbulzemin AI — Faz 4: Üç Seviyeli Hibrit Arama ve Belge Çeşitliliği Testleri.

Kapsam:
1. Seviye 1 Belge Anlam Kartı araması
2. Seviye 2 Bölüm Anlam Kartı araması
3. Seviye 3 Orijinal Parça (FTS5 + Vektör) araması
4. Çok Seviyeli Ağırlıklı Reciprocal Rank Fusion (RRF)
5. Belge Çeşitliliği (tek bir belgenin tüm sonuçları kapatmasını önleme)
6. Proje ve Sözleşme Kodlarında (örn. IZM-2024-101) Kesin Eşleşme Önceliği
7. Türkçe Karakter Normalizasyonu ve Geoteknik Terim Eşleşmesi
8. FastAPI /api/search/multi-level Uç Noktası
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
    SearchHit,
    SectionProfileCard,
    SecurityPolicy,
    StructuralElementType,
)
from services.retrieval_service import MultiLevelSearchResult, RetrievalService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _RetrievalEnv(TypedDict):
    catalog: CatalogModel
    ollama: OllamaModel
    engine: EngineModel
    retrieval: RetrievalService
    doc1_id: int
    doc2_id: int


@pytest.fixture
def test_env() -> Iterator[_RetrievalEnv]:
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        db_path = tmp_path / "test_retrieval.sqlite"
        allowed_root = tmp_path / "archive"
        allowed_root.mkdir()

        policy = SecurityPolicy(allowed_roots=[allowed_root])
        catalog = CatalogModel(db_path=db_path)
        ollama = OllamaModel()

        # 3 Farklı Test Belgesi Oluştur ve İndeksle
        # Belge 1: Geoteknik Sondaj Raporu
        p1 = allowed_root / "sondaj_raporu.docx"
        p1.write_text("Sondaj verileri", encoding="utf-8")
        rec1 = FileInventoryRecord(
            path=str(p1),
            name="sondaj_raporu.docx",
            extension=".docx",
            category=FileCategory.WORD,
            size_bytes=1000,
            sha256="sha_sondaj_1",
            modified_at="2026-03-01T10:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=5,
        )
        sec1 = DocumentSection(
            section_id="SEC-01",
            title="Sondaj ve Zemin Parametreleri",
            level=1,
            element_type=StructuralElementType.HEADING,
            page_start=1,
            page_end=3,
            char_start=0,
            char_end=500,
            content="Bu raporda Kadıköy sahasındaki SPT-N30 değerleri ve kohezyon parametreleri incelenmiştir.",
            parent_section_id=None,
            section_path="1. Sondaj ve Zemin Parametreleri",
        )
        chunks1 = [
            ExtractedChunk(
                chunk_index=0,
                text="Kadıköy Projesi IZM-2024-101 kodlu sahada 5 adet sondaj kuyusu açılmıştır. SPT-N30 ortalama 28 bulunmuştur.",
                char_start=0,
                char_end=110,
                page_number=1,
                section_title="Sondaj ve Zemin Parametreleri",
                section_id="SEC-01",
            ),
            ExtractedChunk(
                chunk_index=1,
                text="Yeraltı su seviyesi zemin yüzeyinden 3.5 metre derindedir. Kohezyon değeri 25 kPa ölçülmüştür.",
                char_start=111,
                char_end=210,
                page_number=2,
                section_title="Sondaj ve Zemin Parametreleri",
                section_id="SEC-01",
            ),
            ExtractedChunk(
                chunk_index=2,
                text="Temel derinliği 4 metre olarak seçilmiştir. Taşıma gücü 220 kPa olarak hesaplanmıştır.",
                char_start=211,
                char_end=300,
                page_number=2,
                section_title="Sondaj ve Zemin Parametreleri",
                section_id="SEC-01",
            ),
            ExtractedChunk(
                chunk_index=3,
                text="Sıvılaşma analizi sonucunda güvenlik katsayısı FS=1.45 bulunmuş olup sıvılaşma riski düşüktür.",
                char_start=301,
                char_end=400,
                page_number=3,
                section_title="Sondaj ve Zemin Parametreleri",
                section_id="SEC-01",
            ),
        ]
        embs1 = [ollama.embed_text(c.text) for c in chunks1]
        doc1_id = catalog.upsert_document(
            record=rec1,
            chunks=chunks1,
            cells=[],
            embeddings=embs1,
            sections=[sec1],
        )

        # Belge 1 Anlam Kartları
        card1_sec = SectionProfileCard(
            doc_id=doc1_id,
            version_id=1,
            index_version_id=1,
            section_db_id=1,
            section_id="SEC-01",
            section_title="Sondaj ve Zemin Parametreleri",
            section_path="1. Sondaj ve Zemin Parametreleri",
            page_start=1,
            page_end=3,
            char_start=0,
            char_end=500,
            summary="Kadıköy sahasında SPT-N30=28, su seviyesi 3.5m ve taşıma gücü 220 kPa tespit edilmiştir.",
            key_concepts=["SPT-N30", "Taşıma Gücü", "Kohezyon", "Sıvılaşma"],
            key_amounts=["220 kPa", "25 kPa", "3.5 m"],
            key_dates=["2026-03-01"],
            exceptions_and_notes=["Sıvılaşma riski FS=1.45 ile emniyetli"],
            source_chunk_ids=[1, 2, 3, 4],
        )
        catalog.save_section_profile(card1_sec, embedding=ollama.embed_text(card1_sec.summary))

        card1_doc = DocumentProfileCard(
            doc_id=doc1_id,
            version_id=1,
            index_version_id=1,
            document_type="Geoteknik Rapor",
            subject="Kadıköy Geoteknik Zemin Araştırma Raporu",
            purpose="Yapı temeli için zemin taşıma gücü ve oturma parametrelerinin belirlenmesi",
            scope="Kadıköy parsel 102/4 sınırları",
            overall_summary="5 sondaj ile Kadıköy sahası incelendi, SPT-N30 değeri 28 ve taşıma gücü 220 kPa belirlendi.",
            key_entities=["Kadıköy Projesi", "İstanbul Zemin Ltd."],
            related_project_codes=["IZM-2024-101"],
            section_map=[{"section_id": "SEC-01", "title": "Sondaj Parametreleri"}],
            section_profile_ids=[1],
        )
        catalog.save_document_profile(card1_doc, embedding=ollama.embed_text(card1_doc.overall_summary))

        # Belge 2: İksa ve Kazık Sözleşmesi
        p2 = allowed_root / "iksa_sozlesmesi.docx"
        p2.write_text("İksa sözleşmesi", encoding="utf-8")
        rec2 = FileInventoryRecord(
            path=str(p2),
            name="iksa_sozlesmesi.docx",
            extension=".docx",
            category=FileCategory.WORD,
            size_bytes=800,
            sha256="sha_iksa_2",
            modified_at="2026-03-05T12:00:00Z",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            page_or_sheet_count=4,
        )
        sec2 = DocumentSection(
            section_id="SEC-MADDE-5",
            title="Madde 5 — Fore Kazık İmalat Şartları",
            level=1,
            element_type=StructuralElementType.CLAUSE,
            page_start=2,
            page_end=3,
            char_start=0,
            char_end=400,
            content="Fore kazık çapı 80 cm, boyu 18 metre olacaktır. İksa imalat bedeli 2.450.000 TL olarak kararlaştırılmıştır.",
            parent_section_id=None,
            section_path="Madde 5 — Fore Kazık İmalat Şartları",
        )
        chunks2 = [
            ExtractedChunk(
                chunk_index=0,
                text="Madde 5 kapsamında Beşiktaş Projesi IZM-2024-205 sahasında 80 cm çaplı 120 adet fore kazık yapılacaktır.",
                char_start=0,
                char_end=115,
                page_number=2,
                section_title="Madde 5 — Fore Kazık İmalat Şartları",
                section_id="SEC-MADDE-5",
            ),
            ExtractedChunk(
                chunk_index=1,
                text="İksa işleri toplam sözleşme bedeli KDV hariç 2.450.000 TL dir. Teslim süresi 45 takvim günüdür.",
                char_start=116,
                char_end=220,
                page_number=3,
                section_title="Madde 5 — Fore Kazık İmalat Şartları",
                section_id="SEC-MADDE-5",
            ),
        ]
        embs2 = [ollama.embed_text(c.text) for c in chunks2]
        doc2_id = catalog.upsert_document(
            record=rec2,
            chunks=chunks2,
            cells=[],
            embeddings=embs2,
            sections=[sec2],
        )

        doc2_v = int(catalog.get_active_document_version(doc2_id)["id"])
        card2_sec = SectionProfileCard(
            doc_id=doc2_id,
            version_id=doc2_v,
            index_version_id=1,
            section_db_id=2,
            section_id="SEC-MADDE-5",
            section_title="Madde 5 — Fore Kazık İmalat Şartları",
            section_path="Madde 5 — Fore Kazık İmalat Şartları",
            page_start=2,
            page_end=3,
            char_start=0,
            char_end=400,
            summary="80 cm çaplı 120 adet fore kazık iksa sistemi ve 2.450.000 TL sözleşme bedeli.",
            key_concepts=["Fore Kazık", "İksa", "Sözleşme Bedeli"],
            key_amounts=["2.450.000 TL", "80 cm", "18 m"],
            key_dates=["45 gün"],
            exceptions_and_notes=["Gecikme cezası günlük binde 2"],
            source_chunk_ids=[5, 6],
        )
        catalog.save_section_profile(card2_sec, embedding=ollama.embed_text(card2_sec.summary))

        card2_doc = DocumentProfileCard(
            doc_id=doc2_id,
            version_id=doc2_v,
            index_version_id=1,
            document_type="İksa Sözleşmesi",
            subject="Beşiktaş Derin Kazı İksa ve Fore Kazık Sözleşmesi",
            purpose="Derin kazı güvenliğinin fore kazık ve ankrajlarla sağlanması",
            scope="Beşiktaş Projesi IZM-2024-205",
            overall_summary="Beşiktaş sahasında 80 cm fore kazık imalatı, 2.450.000 TL bedel ve 45 gün teslim süreli sözleşme.",
            key_entities=["Beşiktaş Projesi", "İstanbul Zemin Ltd.", "Yüklenici A.Ş."],
            related_project_codes=["IZM-2024-205"],
            section_map=[{"section_id": "SEC-MADDE-5", "title": "Fore Kazık Şartları"}],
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
            yield _RetrievalEnv(
                catalog=catalog,
                ollama=ollama,
                engine=engine,
                retrieval=engine.retrieval_service,
                doc1_id=doc1_id,
                doc2_id=doc2_id,
            )
        finally:
            catalog.close()
            engine.catalog.close()


def test_faz4_01_search_level1_document_profiles(test_env):
    """Seviye 1 Belge Anlam Kartlarında (document_profiles) arama doğru sonuç verir."""
    retrieval: RetrievalService = test_env["retrieval"]

    # Kadıköy projesi genel kapsam sorgusu
    results = retrieval._search_level1_document_profiles(
        query="Kadıköy Geoteknik Zemin Raporu",
        query_vector=test_env["ollama"].embed_text("Kadıköy Geoteknik Zemin Raporu"),
        limit=5,
    )

    assert len(results) > 0
    top_hit = results[0]
    assert top_hit.level == 1
    assert top_hit.doc_id == test_env["doc1_id"]
    assert "Kadıköy" in top_hit.title
    assert "SPT-N30" in top_hit.content or "Kadıköy" in top_hit.content


def test_faz4_02_search_level2_section_profiles(test_env):
    """Seviye 2 Bölüm Anlam Kartlarında (section_profiles) özet ve kavramlar üzerinden arama çalışır."""
    retrieval: RetrievalService = test_env["retrieval"]

    results = retrieval._search_level2_section_profiles(
        query="Fore kazık çapı ve iksa sözleşme bedeli ne kadar?",
        query_vector=test_env["ollama"].embed_text("Fore kazık çapı ve iksa sözleşme bedeli ne kadar?"),
        limit=5,
    )

    assert len(results) > 0
    top_hit = results[0]
    assert top_hit.level == 2
    assert top_hit.doc_id == test_env["doc2_id"]
    assert "Fore Kazık" in top_hit.title or "Madde 5" in top_hit.title
    assert "2.450.000 TL" in top_hit.content


def test_faz4_03_search_level3_chunks_fts_and_vector(test_env):
    """Seviye 3 ham metin parçalarında FTS5 + Vektör hibrit RRF araması çalışır."""
    retrieval: RetrievalService = test_env["retrieval"]

    results = retrieval._search_level3_chunks(
        query="SPT-N30 taşıma gücü",
        query_vector=test_env["ollama"].embed_text("SPT-N30 taşıma gücü"),
        limit=5,
    )

    assert len(results) > 0
    top_hit = results[0]
    assert top_hit.level == 3
    assert any("SPT-N30" in r.content for r in results)
    assert any("taşıma gücü" in r.content.lower() for r in results)


def test_faz4_04_multi_level_rrf_combines_all_three_levels(test_env):
    """Çok seviyeli RRF, 3 seviyeden gelen sonuçları ağırlıklandırarak bütüncül listeler."""
    retrieval: RetrievalService = test_env["retrieval"]

    results = retrieval.search_multi_level(
        query="Kadıköy zemin sondajı SPT ve taşıma gücü",
        top_k=5,
        max_per_document=3,
    )

    assert len(results) >= 2
    levels_found = {r.level for r in results}
    # En az 2 farklı seviyeden (ör. Belge veya Bölüm kartı ve ham parça) sonuç gelmeli
    assert len(levels_found) >= 2
    # En üst sonuç Kadıköy belgesine ait olmalı
    assert results[0].doc_id == test_env["doc1_id"]


def test_faz4_05_document_diversity_prevents_single_document_monopoly(test_env):
    """Belge çeşitliliği (max_per_document=1), tek bir belgenin tüm sonuçları kapatmasını önler."""
    retrieval: RetrievalService = test_env["retrieval"]

    # Her iki belgede de 'proje' ve teknik terimler var
    results = retrieval.search_multi_level(
        query="Projesi zemin imalatı raporu ve sözleşmesi",
        top_k=4,
        max_per_document=1,  # Belge başına sadece 1 sonuca izin ver
    )

    # doc_id'ler benzersiz olmalı, monopolleşme olmamalı
    doc_ids = [r.doc_id for r in results]
    assert len(doc_ids) == len(set(doc_ids))
    assert test_env["doc1_id"] in doc_ids
    assert test_env["doc2_id"] in doc_ids


def test_faz4_06_exact_project_code_prioritized(test_env):
    """Tireli proje kodları (IZM-2024-205) arandığında ilgili sözleşme en üstte gelir."""
    engine: EngineModel = test_env["engine"]

    results = engine.search_multi_level(
        query="IZM-2024-205",
        top_k=3,
    )

    assert len(results) > 0
    top = results[0]
    assert top.doc_id == test_env["doc2_id"]


@pytest.mark.parametrize(("query", "similar_name", "target_name", "similar_text", "target_text"), [
    ("(Mart Denetim Raporu.pdf) içinde bulgu nedir?", "Denetim Raporu.pdf", "Mart Denetim Raporu.pdf", "bulgu", "bulgu"),
    ("(Denetim Raporu.pdf) içinde bulgu nedir?", "Denetim Raporu.xlsx", "Denetim Raporu.pdf", "bulgu", "bulgu"),
    ("Şantiye Raporu.pdf içindeki bulgu", "Şantiye Raporu.xlsx", "S\u0327antiye Raporu.pdf", "bulgu", "bulgu"),
    ("20/06/2022 tarihli form", "Form 21.06.22.pdf", "Form 20.06.22.pdf", "form", "form"),
    ("20/06/2022 tarihli form", "Form_2022-06-21.pdf", "Form_2022-06-20.pdf", "form", "form"),
    ("FGH2022000335643 numaralı fatura", "Fatura B.pdf", "Fatura A.pdf", "FGH20220003356434", "FGH2022000335643"),
    ("ABK-2024-123 kodlu proje", "Rapor ABK-2024-1234.pdf", "Rapor ABK_2024_123.pdf", "rapor", "rapor"),
    ("4. döneminde verilen beyanname", "Beyan 2.Dönem.pdf", "Beyan 4.Dönem.pdf", "beyan", "beyan"),
])
def test_explicit_document_references_break_close_rankings(query, similar_name, target_name, similar_text, target_text):
    service = RetrievalService(catalog=None, ollama=None)
    similar = MultiLevelSearchResult(3, 1, 0, similar_name, similar_text, '', similar_name)
    target = MultiLevelSearchResult(3, 2, 0, target_name, target_text, '', target_name)
    target_second_chunk = MultiLevelSearchResult(3, 2, 0, target_name, 'İkinci kesit', '', target_name)
    items = {'similar': similar, 'target': target, 'target_second': target_second_chunk}
    scores = {'similar': 0.0246, 'target': 0.0242, 'target_second': 0.0240}

    results = service._rank_multi_level_candidates(query, scores, items, top_k=3, max_per_document=1)

    assert [hit.doc_id for hit in results] == [2, 1]
    results = service._rank_multi_level_candidates('genel bilgi', scores, items, top_k=3, max_per_document=1)
    assert [hit.doc_id for hit in results] == [1, 2]


def test_chat_hybrid_search_prefers_requested_file(test_env, monkeypatch):
    engine = test_env["engine"]
    nearby = SearchHit(doc_id=1, file_path="", file_name="Denetim.pdf", chunk_id=1, chunk_index=0,
                       score=1.0, search_source="fts5", snippet="Denetim raporu ve bulgular")
    exact = SearchHit(doc_id=2, file_path="", file_name="Denetim.xlsx", chunk_id=2, chunk_index=0,
                      score=0.9, search_source="fts5", snippet="Denetim raporu ve bulgular")
    monkeypatch.setattr(engine.catalog, "search_fts5", lambda *args, **kwargs: [nearby, exact])
    monkeypatch.setattr(engine, "search_vector", lambda *args, **kwargs: [nearby, exact])

    assert engine.search_hybrid_rrf("Denetim raporu ve bulgular", top_k=1)[0].doc_id == 1
    assert engine.search_hybrid_rrf("Denetim.xlsx içindeki bulgular", top_k=1)[0].doc_id == 2


def test_faz4_07_turkish_normalization_and_case_insensitivity(test_env):
    """Türkçe küçük/büyük harf ve noktalama farklılıklarında arama doğru eşleşir."""
    retrieval: RetrievalService = test_env["retrieval"]

    # 'KADIKÖY' ve 'kadikoy'
    res_upper = retrieval.search_multi_level(query="KADIKÖY SONDAJ", top_k=3)
    res_lower = retrieval.search_multi_level(query="kadikoy sondaj", top_k=3)

    assert len(res_upper) > 0
    assert len(res_lower) > 0
    assert res_upper[0].doc_id == test_env["doc1_id"]
    assert res_lower[0].doc_id == test_env["doc1_id"]


def test_faz4_08_fastapi_multi_level_search_endpoint(test_env):
    """FastAPI /api/search/multi-level uç noktası beklenen JSON şemasını döner."""
    engine: EngineModel = test_env["engine"]
    main_vm = MainViewModel(engine=engine)
    app = create_app(main_vm)
    client = TestClient(app)

    response = client.post(
        "/api/search/multi-level",
        json={"query": "Fore kazık imalat bedeli", "top_k": 3, "max_per_document": 2},
    )

    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) > 0
    first = data[0]
    assert "level" in first
    assert "score" in first
    assert "file_path" in first
    assert "content" in first
    assert first["level"] in (1, 2, 3)
