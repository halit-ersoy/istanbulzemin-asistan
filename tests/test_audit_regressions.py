"""İstanbulzemin AI — Gerçek Veri Denetimi Regresyon Testleri.

Bu testler, `iz-pilot.db` gerçek belge denetimi sırasında tespit edilip giderilen
planlama, FTS5 sayısal arama, snippet kırpma, bölüm bağlamı genişletme,
uzun belge özetleme, isimli çoklu-belge karşılaştırma ve halüsinasyon engelleme
hatalarının tekrar oluşmamasını güvence altına alır.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from models.engine_model import EngineModel
from models.provider_model import ProviderModel
from models.schemas import (
    ConfidentialityLevel,
    ResearchStrategy,
    SearchHit,
    SectionProfileCard,
    SecurityPolicy,
)
from services.query_planner_service import QueryPlannerService
from services.retrieval_service import MultiLevelSearchResult


def test_query_planner_avoids_false_yiufe_code_and_maliyet_analytics(tmp_path: Path):
    planner = QueryPlannerService(SecurityPolicy(allowed_roots=[tmp_path]))

    plan_yiufe = planner.plan_query(
        "Yİ-ÜFE endeksi artışı yüzde kaçın üzerinde olursa maliyet bedeli endekslenebilir?"
    )
    assert "Yİ-ÜFE" not in plan_yiufe.target_documents
    assert plan_yiufe.strategy != ResearchStrategy.STRUCTURED_ANALYTICS
    assert plan_yiufe.requires_math is False

    plan_exact = planner.plan_query("Vakıfbank belgesini getir, tarih ve kredi tutarı nedir?")
    assert plan_exact.strategy == ResearchStrategy.EXACT_DOCUMENT

    # Tekil fatura / PDF alanı okuma sorguları STRUCTURED_ANALYTICS'e düşmemeli
    plan_inv = planner.plan_query(
        "Boş Dekorasyon tarafından kesilen ikinci faturada (26-2.pdf) KDV dahil ödenecek toplam tutar nedir?"
    )
    assert plan_inv.strategy != ResearchStrategy.STRUCTURED_ANALYTICS
    assert plan_inv.requires_math is False

    # Gerçek analitik sorgusu hâlâ STRUCTURED_ANALYTICS kalmalı
    plan_calc = planner.plan_query("Toplam personel maaş maliyeti ve ortalama hakediş hesapla")
    assert plan_calc.strategy == ResearchStrategy.STRUCTURED_ANALYTICS
    assert plan_calc.requires_math is True


def test_fts5_numeric_tokens_and_full_snippet_retention(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    long_body = ("Standart muhasebe kayıt açıklaması ve kontrol satırı. " * 14) + "Hesap kodu 193 peşin ödenen vergiler tutarı 1.952.459,02 TL (tarih 11.11.2026)."
    (archive / "muhasebe_test.md").write_text(
        f"# Muhasebe Kayıtları\n\n## Stopaj Detayı\n{long_body}\n",
        encoding="utf-8",
    )

    policy = SecurityPolicy(allowed_roots=[archive])
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "num_fts.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])

        # 3+ haneli sayısal sorgular FTS5 ile yakalanmalı
        hits_193 = engine.catalog.search_fts5("193", top_k=5)
        assert hits_193
        assert hits_193[0].section_id is not None
        # Snippet 450 karakterde kesilmemeli, sonundaki tutar ve tarih korunmalı
        assert len(hits_193[0].snippet) > 450
        assert "1.952.459,02" in hits_193[0].snippet
        assert "11.11.2026" in hits_193[0].snippet

        # Retrieval katmanı L3 de tam metni ve section_id'yi korumalı
        l3_hits = engine.retrieval_service.search_multi_level("193 stopaj", top_k=3)
        assert l3_hits
        assert any("1.952.459,02" in h.content for h in l3_hits)

        # Çok kelimeli alakasız sorgu sırf içinde rastgele 3 haneli sayı var diye gürültü dönmemeli
        noise = engine.catalog.search_fts5("Mars kolonisi 193 nolu üs oksijen basıncı nedir?", top_k=5)
        assert noise == []
    finally:
        engine.close()


def test_expand_section_context_centers_around_matched_chunk(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    # 6 uzun paragraflı tek bir bölüm oluştur ki >3 chunk üretilsin
    paras = [f"Paragraf {i}: Arşiv genel açıklaması ve standart prosedür metni. " * 12 for i in range(6)]
    paras[4] = "Paragraf 4: Kritik hedef veri burada — Vakıfbank rotatif kredi limiti 1.500.000,00 TL ve vade 11.11.2026."
    content = "# Ana Rapor\n\n## Tek Uzun Bölüm\n" + "\n\n".join(paras)
    doc_path = archive / "uzun_bolum.md"
    doc_path.write_text(content, encoding="utf-8")

    policy = SecurityPolicy(allowed_roots=[archive])
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "expand.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])
        row = engine.catalog._conn.execute(
            "SELECT id, doc_id, section_id, text, page_number FROM chunks WHERE text LIKE '%1.500.000,00%'"
        ).fetchone()
        assert row is not None
        sec_chunks = engine.catalog.get_chunks_for_section(int(row["doc_id"]), str(row["section_id"]))
        assert len(sec_chunks) >= 4

        top_hit = MultiLevelSearchResult(
            level=3,
            doc_id=int(row["doc_id"]),
            score=1.0,
            title="Tek Uzun Bölüm",
            content=str(row["text"]),
            file_path=str(doc_path),
            file_name=doc_path.name,
            chunk_id=int(row["id"]),
            section_id=str(row["section_id"]),
            page_number=row["page_number"],
        )
        expanded = engine.research_service._expand_section_context(top_hit, query="Vakıfbank rotatif kredi")
        assert "1.500.000,00" in expanded
        assert "11.11.2026" in expanded
    finally:
        engine.close()


def test_document_summary_sends_all_original_sections(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    sections_md = ["# Büyük Broşür\n"] + [
        f"## Bölüm {i}: Konu {i}\nBölüm {i} detaylı kuralı: madde oranı %{10 + i}.\n"
        for i in range(1, 13)
    ]
    doc_path = archive / "brosur_12bolum.md"
    doc_path.write_text("\n".join(sections_md), encoding="utf-8")

    policy = SecurityPolicy(allowed_roots=[archive])
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "summary12.db",
        use_structural_chunking=True,
        build_hierarchical_profiles=False,
    )
    try:
        engine.scan_and_index([archive])
        doc = engine.catalog.get_all_documents()[0]
        doc_id = int(doc["id"])
        ver_row = engine.catalog._conn.execute(
            "SELECT id FROM document_versions WHERE doc_id = ? AND is_active = 1",
            (doc_id,),
        ).fetchone()
        version_id = int(ver_row["id"])
        iv_id = engine.catalog.ensure_default_index_version()
        sections = engine.catalog.get_sections_by_doc_id(doc_id)
        for i in range(1, 13):
            sec_db_id = int(sections[min(i - 1, len(sections) - 1)]["id"]) if sections else i
            engine.catalog.save_section_profile(
                SectionProfileCard(
                    doc_id=doc_id,
                    version_id=version_id,
                    index_version_id=int(iv_id),
                    section_db_id=sec_db_id,
                    section_id=f"SEC-{i:03d}",
                    section_title=f"Bölüm {i}: Konu {i}",
                    section_path=f"Büyük Broşür > Bölüm {i}",
                    page_start=i,
                    page_end=i,
                    char_start=(i - 1) * 80,
                    char_end=i * 80,
                    summary=f"Bölüm {i} özeti — oran %{10 + i}",
                    key_concepts=[f"Konu {i}"],
                    key_amounts=[f"%{10 + i}"],
                    key_dates=[],
                )
            )

        captured_blocks: list[dict] = []

        def fake_synth(question, evidence_blocks, strategy_label, doc_confidentialities, **kwargs):
            captured_blocks.extend(evidence_blocks)
            assert kwargs.get("max_blocks", 0) >= len(evidence_blocks)
            return "Tüm 12 bölüm özetlendi [brosur_12bolum.md, s.12].", "local_qwen3", []

        engine.provider.synthesize_research_blocks = fake_synth
        res = engine.plan_and_research("brosur_12bolum belgesinin tamamını özetle", max_steps=5)
        assert res.strategy == ResearchStrategy.DOCUMENT_SUMMARY
        joined = "".join(block["content"] for block in captured_blocks)
        snapshot = engine.catalog.get_extraction(version_id)
        assert joined == snapshot["full_text"]
        for i in range(1, 13):
            assert f"%{10 + i}" in joined
    finally:
        engine.close()


def test_multi_doc_compare_resolves_named_documents_only(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "Vakifbank.md").write_text("# Vakıfbank Talimatı\n11.11.2026 tarihli 1.500.000 TL rotatif kredi.\n", encoding="utf-8")
    (archive / "Muhasebe.md").write_text("# Muhasebe Kayıtları\n193 hesap kodu ve binek oto amortismanı.\n", encoding="utf-8")
    (archive / "Alakasiz_Brochure.md").write_text("# 2022 Gayrimenkul Broşürü\n5 yıl içinde satış halinde değer artış kazancı.\n", encoding="utf-8")

    policy = SecurityPolicy(allowed_roots=[archive])
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "compare_named.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])
        res = engine.plan_and_research(
            "Vakıfbank talimatı ile Muhasebe kayıtları belgelerini karşılaştır",
            max_steps=4,
        )
        assert res.strategy == ResearchStrategy.MULTI_DOCUMENT_COMPARE
        source_names = {s["file_name"] for s in res.sources_cited}
        assert source_names == {"Vakifbank.md", "Muhasebe.md"}
    finally:
        engine.close()


def test_answer_question_abstains_on_missing_code_and_llm_no_evidence(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "sozlesme_101.md").write_text(
        "# Sözleşme Teslim Süresi\nIZM-2024-101 kodlu sözleşmenin teslim süresi 120 gündür.\n",
        encoding="utf-8",
    )

    policy = SecurityPolicy(allowed_roots=[archive], allow_cloud_for_internal=False)
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "abstain_code.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])

        # 1. Olmayan proje kodu (XZQ-999) ortak kelimelere rağmen reddedilmeli
        ans_missing = engine.answer_question("XZQ-999 kodlu sözleşmenin teslim süresi nedir?")
        assert ans_missing.abstained is True
        assert ans_missing.citations == []

        # 2. Provider LLM metinde 'bilgi yer almamaktadır' dediyse abstained=True + citations=[] olmalı
        provider = ProviderModel(policy)
        provider.call_ollama_api = MagicMock(
            return_value="Verilen kanıtlarda bu soruya ilişkin bilgi yer almamaktadır."
        )
        payload = provider.synthesize_answer(
            question="Soru?",
            hits=[
                SearchHit(
                    doc_id=1,
                    file_path=str(archive / "sozlesme_101.md"),
                    file_name="sozlesme_101.md",
                    chunk_id=1,
                    chunk_index=0,
                    score=0.42,
                    search_source="hybrid_rrf",
                    snippet="IZM-2024-101 teslim süresi 120 gün",
                )
            ],
            doc_confidentialities={1: ConfidentialityLevel.INTERNAL},
            prefer_cloud=False,
        )
        assert payload.abstained is True
        assert payload.citations == []
        # INTERNAL belge için 'Gizli belge tespit edildi' yazmamalı
        assert any("Kurum içi belge tespit edildi" in n for n in payload.security_notes)
        assert not any("Gizli belge tespit edildi" in n for n in payload.security_notes)
    finally:
        engine.close()


def test_retrieval_l3_prefers_section_title_and_word_boundary_number(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "muhasebe_ornek.md").write_text(
        "# Muhasebe Kayıtları\n\n"
        "## binek oto gider tah.\n"
        "Kiralama yoluyla edinilen binek oto aylık kira sınırı 37.000 TL.\n\n"
        "## leasing\n"
        "Finansal kiralama sözleşmesi KDVLİ KİRA tutarı 599975.32 TL.\n\n"
        "## kv tah.\n"
        "692 dönem net karı 1934329.69 TL virmanı ve genel tablo kaydı.\n\n"
        "## kv tah stopaj\n"
        "193 YILLARA YAYGIN İNŞAAT VE ONARIM İŞİ STOPAJ KESİNTİSİ tutarı 1952459.02 TL.\n",
        encoding="utf-8",
    )

    policy = SecurityPolicy(allowed_roots=[archive])
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "l3_specificity.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])
        qv1 = engine.ollama.embed_text("leasing finansal kiralama tutarı nedir")
        l3_leasing = engine.retrieval_service._search_level3_chunks(
            "Muhasebe kayıt örneklerinde leasing (finansal kiralama) tutarı nedir?",
            qv1,
            limit=10,
        )
        assert l3_leasing
        assert "599975.32" in l3_leasing[0].content

        qv2 = engine.ollama.embed_text("193 hesap kodu ve stopaj tutarı nedir")
        l3_193 = engine.retrieval_service._search_level3_chunks(
            "Muhasebe kayıt örneklerinde 193 hesap kodu ve stopaj tutarı nedir?",
            qv2,
            limit=10,
        )
        assert l3_193
        assert "1952459.02" in l3_193[0].content

        # Compare prompt should not contain 'dosya_adi.pdf' placeholder or single-topic refusal trap
        prompts: list[str] = []
        engine.provider.call_ollama_api = MagicMock(side_effect=lambda p: prompts.append(p) or "Karşılaştırma özeti.")
        engine.provider.synthesize_research_blocks(
            question="Belge A ile Belge B'yi karşılaştır",
            evidence_blocks=[
                {"doc_id": 1, "file_name": "A.pdf", "page_number": 1, "content": "Belge A kredi"},
                {"doc_id": 2, "file_name": "B.xlsx", "page_number": 1, "content": "Belge B muhasebe"},
            ],
            strategy_label="multi_doc_compare",
            doc_confidentialities={1: ConfidentialityLevel.INTERNAL, 2: ConfidentialityLevel.CONFIDENTIAL},
            prefer_cloud=False,
        )
        assert prompts
        assert "dosya_adi.pdf" not in prompts[0]
        assert "farklı konularda olması eksik kanıt değildir" in prompts[0]
    finally:
        engine.close()


def test_person_name_query_does_not_return_same_surname_sibling(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "Ahmet Yoldaş askerlik.md").write_text(
        "# Askerlik Durum Belgesi\n\n## Kimlik ve Verilecek Kurum\n"
        "Adı Soyadı: Ahmet Yoldaş. Kimlik bilgisi verileceği kurum için düzenlenmiştir.\n",
        encoding="utf-8",
    )
    (archive / "maliyet_raporu.md").write_text(
        "# Maliyet ve Kalite Raporu\n\n## Çalışma Özeti\n"
        "Kalite kontrol ve maliyet analiz bilgileri verilmiştir.\n",
        encoding="utf-8",
    )
    (archive / "Ali Yoldaş İAB.md").write_text(
        "# Giriş\nT.C.\n\n"
        "## Kimlik\n1 Adı ALİ\n\n"
        "## Soyad\n2 Soyadı YOLDAŞ, Baba Adı HÜSEYİN, Doğum Tarihi 1989-02-09 Antakya.\n",
        encoding="utf-8",
    )

    policy = SecurityPolicy(allowed_roots=[archive])
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "person_name.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])
        fts_hits = engine.catalog.search_fts5("ali yoldas kim? bana bilgilerini ver.", top_k=5)
        assert fts_hits
        assert fts_hits[0].file_name == "Ali Yoldaş İAB.md"

        hybrid_hits = engine.search_hybrid_rrf("ali yoldas kim? bana bilgilerini ver.", top_k=5)
        assert hybrid_hits
        assert hybrid_hits[0].file_name == "Ali Yoldaş İAB.md"
    finally:
        engine.close()


def test_provider_analyze_query_for_search_extracts_json_and_matches_ctx(monkeypatch):
    import httpx
    import json as _json

    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_THINK", "0")
    monkeypatch.setenv("ISTANBULZEMIN_OLLAMA_KEEP_ALIVE", "45m")
    monkeypatch.setenv("ISTANBULZEMIN_LLM_MODEL", " qwen3:4b-instruct ")

    provider = ProviderModel(SecurityPolicy())
    assert provider.ollama_model == "qwen3:4b-instruct"

    captured: list[dict] = []

    def fake_post(url, json=None, timeout=None, trust_env=None):
        captured.append(json)
        req = httpx.Request("POST", url)
        if len(captured) == 1:
            return httpx.Response(
                200,
                request=req,
                json={
                    "done": True,
                    "done_reason": "stop",
                    "response": (
                        "<think>Kullanıcı Ali Yoldaş hakkında bilgi soruyor.</think>\n"
                        "```json\n"
                        + _json.dumps(
                            {
                                "entities": ["Ali Yoldaş"],
                                "project_codes": ["izm-2024-101"],
                                "document_hints": ["İAB", "işe giriş"],
                                "search_queries": ["Ali Yoldaş", "Ali Yoldaş İAB"],
                                "intent": "entity_lookup",
                            },
                            ensure_ascii=False,
                        )
                        + "\n```"
                    ),
                },
            )
        return httpx.Response(
            200,
            request=req,
            json={"done": True, "done_reason": "stop", "response": "Sentez yanıtı."},
        )

    monkeypatch.setattr("httpx.post", fake_post)
    analysis = provider.analyze_query_for_search("şu bizim arkadaş ali yoldaş hakkında bilgi ver")
    assert analysis is not None
    assert analysis["entities"] == ["Ali Yoldaş"]
    assert analysis["project_codes"] == ["IZM-2024-101"]
    assert analysis["search_queries"] == ["Ali Yoldaş", "Ali Yoldaş İAB"]
    assert analysis["intent"] == "entity_lookup"

    stage3_out = provider._post_ollama_generate("Test sentezi")
    assert stage3_out == "Sentez yanıtı."
    assert len(captured) == 2
    assert captured[0]["keep_alive"] == "45m"
    assert captured[1]["keep_alive"] == "45m"
    assert captured[0]["options"]["num_ctx"] == captured[1]["options"]["num_ctx"]

    # Geçersiz JSON durumunda None dönmeli (sistem kural tabanlı yedeğe düşebilmeli)
    def fake_bad(url, json=None, timeout=None, trust_env=None):
        return httpx.Response(200, request=httpx.Request("POST", url), json={"done": True, "response": "bozuk cikti"})

    monkeypatch.setattr("httpx.post", fake_bad)
    assert provider.analyze_query_for_search("test") is None


def test_three_stage_ai_pipeline_ask_and_research(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "Ahmet Yoldaş askerlik.md").write_text(
        "# Askerlik Durum Belgesi\n\n## Kimlik\nAdı Soyadı: Ahmet Yoldaş.\n",
        encoding="utf-8",
    )
    (archive / "Ali Yoldaş İAB.md").write_text(
        "# İşten Ayrılış Bildirgesi\n\n## Personel\nAdı ALİ Soyadı YOLDAŞ Baba Adı HÜSEYİN Doğum 1989-02-09.\n",
        encoding="utf-8",
    )

    policy = SecurityPolicy(allowed_roots=[archive], allow_cloud_for_internal=False)
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "three_stage.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])
        stage1_mock = MagicMock(
            return_value={
                "entities": ["Ali Yoldaş"],
                "project_codes": [],
                "document_hints": ["İAB", "bildirge"],
                "search_queries": ["Ali Yoldaş", "Ali Yoldaş İAB"],
                "intent": "entity_lookup",
            }
        )
        engine.provider.analyze_query_for_search = stage1_mock
        engine.provider.call_ollama_api = MagicMock(
            return_value="Ali Yoldaş baba adı Hüseyin, doğum tarihi 1989-02-09 olarak kayıtlıdır [Ali Yoldaş İAB.md, s.1]."
        )

        # Doğal sohbet cümlesi (düşük harfli, uzun) -> 3 Aşamalı AI hattı doğru kişiyi getirmeli
        payload = engine.answer_question(
            "şu bizim arkadaş ali yoldaş hakkında elimizdeki evrakı özetleyebilir misin lütfen?",
            top_k=5,
            prefer_cloud=False,
        )
        assert stage1_mock.call_count == 1
        assert payload.abstained is False
        assert payload.citations
        assert payload.citations[0]["file_name"] == "Ali Yoldaş İAB.md"
        assert all(c["file_name"] != "Ahmet Yoldaş askerlik.md" for c in payload.citations)
        assert any("AI Sorgu Analizi (1. Aşama)" in n for n in payload.security_notes)

        # plan_and_research -> Stage 1 alt akışı lowercase varlığı ENTITY_RELATION stratejisine yükseltmeli
        res = engine.plan_and_research(
            "şu bizim arkadaş ali yoldaş hakkında evrakları bul",
            max_steps=5,
            prefer_cloud=False,
        )
        assert res.plan.ai_analysis_used is True
        assert res.strategy == ResearchStrategy.ENTITY_RELATION
        assert "Ali Yoldaş" in res.plan.target_entities
        assert any(s["file_name"] == "Ali Yoldaş İAB.md" for s in res.sources_cited)

        # Olmayan proje kodu (XZQ-999) yine reddedilmeli
        abs_payload = engine.answer_question("XZQ-999 kodlu sözleşme nerede?", prefer_cloud=False)
        assert abs_payload.abstained is True
    finally:
        engine.close()


def test_numeric_guard_joins_vertical_digits_and_turkish_dates():
    from services.answer_validation import unsupported_numbers

    src = (
        "SOSYAL GÜVENLİK SİCİL NUMARASI (T.C.Kimlik Numarası)\n"
        "1\n1\n5\n3\n7\n4\n7\n8\n4\n2\n2\n"
        "7. Doğum Tarihi: 01.09.2004\n"
        "16. İşe Başladığı Tarih: 05.11.2026\n"
        "13üncü madde ve 5510,4857,5953,854ve 2821 sayılı kanunlar\n"
        "ESKİ\n2\n4342\n01\n01\n1371647\n034\n27\n32\n000\n23\nVergi Numarası\n4810538116"
    )
    ok_answer = (
        "T.C. Kimlik Numarası: 11537478422. Doğum Tarihi: 1 Eylül 2004. "
        "İşe Giriş: 5 Kasım 2026. SGK İşyeri Sicil: 24342010113716470342732000, "
        "Vergi No: 4810538116. İlgili kanunlar: 5510, 4857, 5953, 854, 2821 (13. madde)."
    )
    assert unsupported_numbers(ok_answer, src) == []

    bad_answer = ok_answer + " Maaşı 99999 TL ve kodu 777888 dir."
    assert unsupported_numbers(bad_answer, src) == ["777888", "99999"]


def test_fragmented_sgk_form_expands_all_chunks_and_allows_full_permissions(tmp_path: Path, monkeypatch):
    from views import cli_view

    archive = tmp_path / "archive"
    archive.mkdir()
    # 30+ ayrı küçük bölümden oluşan SGK İGB formu simülasyonu
    sections = [
        "# T.C.",
        "## SOSYAL GÜVENLİK KURUMU\nSOSYAL GÜVENLİK KURUMU",
        "## SİGORTALI İŞE GİRİŞ BİLDİRGESİ\nREFERANS KODU:538352090\nT.C.Kimlik Numarası\n1\n1\n5\n3\n7\n4\n7\n8\n4\n2\n2",
        "## 1. Adı\nHALİT",
        "## 2. Soyad\nERSOY",
        "## 4. Baba Adı\nHASAN HÜSEYİN",
        "## 5. Ana Adı\nKÜBRA",
        "## 6. Doğum Yeri\nBAYRAMPAŞA",
        "## 7. Doğum Tarihi\n01.09.2004",
        "## 13. Kurumu\nSicil Numarası\n3407202508890",
        "## 16. Sigortalının işe başladığı tarih\n05.11.2026",
        "## 17. Meslek Adı ve Kodu\nBilişim Sistemleri Mühendisi-2511.07",
        "## 23. Vergi Numarası\n4810538116",
        "## 24. İşverenin Ünvanı\nİSTANBUL ZEMİN MÜHENDİSLİĞİ İNŞAAT SANAYİ VE TİCARET ANONİM",
    ] + [f"## Ek Satır {i}\nForm alanı {i}." for i in range(15, 32)]
    (archive / "Halit Ersoy İGB 05 11 26.md").write_text("\n\n".join(sections), encoding="utf-8")

    policy = SecurityPolicy(
        allowed_roots=[archive],
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "sgk_full.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])
        engine.provider.analyze_query_for_search = MagicMock(
            return_value={
                "entities": ["Halit Ersoy"],
                "project_codes": [],
                "document_hints": [],
                "search_queries": ["Halit Ersoy"],
                "intent": "entity_lookup",
            }
        )
        captured_prompts: list[str] = []

        def fake_ollama(prompt: str) -> str:
            captured_prompts.append(prompt)
            return (
                "Halit Ersoy'un T.C. Kimlik Numarası 11537478422, doğum yeri Bayrampaşa, "
                "doğum tarihi 01.09.2004, mesleği Bilişim Sistemleri Mühendisi (2511.07) "
                "ve işvereni İstanbul Zemin Mühendisliği A.Ş. (Vergi No: 4810538116) olarak kayıtlıdır."
            )

        engine.provider.call_ollama_api = fake_ollama
        payload = engine.answer_question("halit ersoy kim? bana bilgilerini ver. tc si ne?", prefer_cloud=False)
        assert payload.provider_used == "local_qwen3"
        assert "11537478422" in payload.answer_text
        assert captured_prompts
        # Parçalı formun sonundaki bilgiler de modele eksiksiz ulaşmalı
        assert "BAYRAMPAŞA" in captured_prompts[0]
        assert "Bilişim Sistemleri Mühendisi-2511.07" in captured_prompts[0]
        assert "4810538116" in captured_prompts[0]

        # Varsayılan CLI/Web VM tüm modeller için tam izinle gelmeli
        monkeypatch.delenv("ISTANBULZEMIN_ALLOW_CLOUD", raising=False)
        monkeypatch.delenv("ISTANBULZEMIN_ALLOW_CLOUD_CONFIDENTIAL", raising=False)
        monkeypatch.setattr("models.settings_model.archive_roots", lambda: [archive])
        default_vm = cli_view.get_default_vm(db_path=str(tmp_path / "sgk_default.db"))
        try:
            assert default_vm.security_policy.allow_cloud_for_internal is True
            assert default_vm.security_policy.allow_cloud_for_confidential is True
        finally:
            default_vm.close()
    finally:
        engine.close()


def test_multi_entity_balanced_retrieval_and_research(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    # Birinci kişinin 5 ayrı belgesi (tek havuzda top_k=5 kota sınırını doldurabilecek senaryo)
    for idx in range(1, 6):
        (archive / f"Ali Yoldaş İAB {idx}.md").write_text(
            f"# İşten Ayrılış Bildirgesi {idx}\n\n"
            f"## Personel\nAdı ALİ Soyadı YOLDAŞ TC Kimlik 22446688002 Belge {idx}.\n",
            encoding="utf-8",
        )
    # İkinci kişinin dikey rakamlı SGK İGB belgesi (tek belge)
    (archive / "Halit Ersoy İGB 05 11 26.md").write_text(
        "# SİGORTALI İŞE GİRİŞ BİLDİRGESİ\n\n"
        "## Kimlik\nAdı HALİT Soyadı ERSOY T.C.Kimlik Numarası\n"
        "1\n1\n5\n3\n7\n4\n7\n8\n4\n2\n2\n",
        encoding="utf-8",
    )

    policy = SecurityPolicy(
        allowed_roots=[archive],
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    engine = EngineModel(
        security_policy=policy,
        db_path=tmp_path / "multi_entity.db",
        use_structural_chunking=True,
    )
    try:
        engine.scan_and_index([archive])
        engine.provider.analyze_query_for_search = MagicMock(
            return_value={
                "entities": ["Halit Ersoy", "Ali Yoldaş"],
                "project_codes": [],
                "document_hints": ["TC kimlik", "İGB", "İAB"],
                "search_queries": ["Halit Ersoy TC kimlik", "Ali Yoldaş TC kimlik"],
                "intent": "comparison",
            }
        )

        captured_prompts: list[str] = []

        def fake_ollama(prompt: str) -> str:
            captured_prompts.append(prompt)
            return (
                "Halit Ersoy T.C. Kimlik Numarası 11537478422 [Halit Ersoy İGB 05 11 26.md], "
                "Ali Yoldaş T.C. Kimlik Numarası 22446688002 [Ali Yoldaş İAB 1.md]."
            )

        engine.provider.call_ollama_api = fake_ollama

        # 1) Standart ask (top_k=5): Her iki kişinin de belgesi bağlama ve alıntılara girmeli
        payload = engine.answer_question(
            "halit ersoy ve ali yoldas kisilerinin tc kimlik numaralarinin arasindaki farki bul",
            top_k=5,
            prefer_cloud=False,
        )
        assert payload.abstained is False
        assert "11537478422" in payload.answer_text
        assert "22446688002" in payload.answer_text
        cited_names = {str(c["file_name"]) for c in payload.citations}
        assert "Halit Ersoy İGB 05 11 26.md" in cited_names
        assert any(name.startswith("Ali Yoldaş İAB") for name in cited_names)
        assert captured_prompts
        assert "HALİT" in captured_prompts[-1]
        assert "22446688002" in captured_prompts[-1]

        # 2) Planlı araştırma (comparison -> MULTI_DOCUMENT_COMPARE): İki kişi de kaynakta olmalı
        res_cmp = engine.plan_and_research(
            "halit ersoy ve ali yoldas tc kimlik numaralari karsilastir",
            max_steps=5,
            prefer_cloud=False,
        )
        cmp_files = {str(s["file_name"]) for s in res_cmp.sources_cited}
        assert "Halit Ersoy İGB 05 11 26.md" in cmp_files
        assert any(name.startswith("Ali Yoldaş İAB") for name in cmp_files)

        # 3) Planlı araştırma (entity_lookup -> ENTITY_RELATION): İki kişi de kaynakta olmalı
        engine.provider.analyze_query_for_search = MagicMock(
            return_value={
                "entities": ["Halit Ersoy", "Ali Yoldaş"],
                "project_codes": [],
                "document_hints": [],
                "search_queries": ["Halit Ersoy", "Ali Yoldaş"],
                "intent": "entity_lookup",
            }
        )
        res_ent = engine.plan_and_research(
            "halit ersoy ve ali yoldas evraklarini getir",
            max_steps=5,
            prefer_cloud=False,
        )
        assert res_ent.strategy == ResearchStrategy.ENTITY_RELATION
        ent_files = {str(s["file_name"]) for s in res_ent.sources_cited}
        assert "Halit Ersoy İGB 05 11 26.md" in ent_files
        assert any(name.startswith("Ali Yoldaş İAB") for name in ent_files)
    finally:
        engine.close()
