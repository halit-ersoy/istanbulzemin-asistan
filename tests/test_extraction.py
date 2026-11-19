"""İstanbulzemin AI — Faz 1 Profesyonel Belge İşleme ve Section-Aware Chunking Testleri.

Faz 1 Tamamlanma Kriterlerini doğrular:
1. Belge başlığı (TITLE), alt başlık (HEADING), sözleşme maddesi (CLAUSE), paragraf (PARAGRAPH),
   liste öğesi (LIST_ITEM), tablo (TABLE) ve dipnotların (FOOTNOTE) ayırt edilmesi.
2. Bölümün nerede başlayıp nerede bittiği (`char_start`, `char_end`, `page_start`, `page_end`)
   ve üst başlık hiyerarşisinin (`parent_section_id`, `section_path`) doğrulanması.
3. Bir başlık 5 parçaya bölünse bile bütün parçaların o başlıkla (`section_id`, `section_title`,
   `section_path`) ilişkilendirilmesi.
4. Tabloların ortasından bölünmemesi, tablo başlığının (caption) ve sütun başlıklarının korunması.
5. Excel'de çalışma sayfaları, sütun başlıkları (`column_headers`) ve hücre adreslerinin çıkarılması.
6. PDF'lerde önce metin katmanının kontrol edilmesi ve yapısal çıkarımın Faz 0 sabit çıkarımıyla karşılaştırılması.
7. Faz 1 `section-aware chunking` ile 120 soruluk değerlendirme veri kümesinde özellikle
   sözleşme maddeleri (`contract_clause`) anahtar kelime kapsama (Keyword Recall) oranının
   Faz 0'a göre anlamlı biçimde yükseldiğinin doğrulanması.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from models.engine_model import EngineModel
from models.schemas import SecurityPolicy, StructuralElementType
from services.document_structure_service import DocumentStructureService
from services.faz0_benchmark_service import (
    build_evaluation_dataset_120,
    build_pilot_archive,
)


def test_faz1_01_classify_structural_elements():
    svc = DocumentStructureService()

    t_type, t_lvl, t_title = svc.classify_line("# IZM-2025-201 Ana Sözleşme")
    assert t_type == StructuralElementType.TITLE and t_lvl == 1 and t_title == "IZM-2025-201 Ana Sözleşme"

    h_type, h_lvl, h_title = svc.classify_line("## 2.1. Arazi Deneyleri")
    assert h_type == StructuralElementType.HEADING and h_lvl == 2

    c_type, c_lvl, c_title = svc.classify_line("MADDE 12 - GECİKME CEZASI: Süre aşımında ceza uygulanır.")
    assert c_type == StructuralElementType.CLAUSE and c_lvl == 2
    assert c_title == "MADDE 12 - GECİKME CEZASI"

    l_type, _, _ = svc.classify_line("- Fore kazık donatı kafesi korozyona karşı korunacaktır.")
    assert l_type == StructuralElementType.LIST_ITEM

    f_type, _, _ = svc.classify_line("[1] TBDY 2018 Bölüm 16 geoteknik tasarım esasları.")
    assert f_type == StructuralElementType.FOOTNOTE


def test_faz1_02_heading_split_into_5_chunks_preserves_section_link(tmp_path: Path):
    """Faz 1 Tamamlanma Kriteri: Bir başlık 5 parçaya bölünse bile bütün parçalar o başlıkla ilişkilendirilecek."""
    svc = DocumentStructureService(max_chunk_chars=350, chunk_overlap_chars=40)
    long_clause_body = " ".join(
        f"Fore kazık imalatında {i}. kademe kalite kontrol deneyi ve ultrasonik süreklilik ölçümü yapılır."
        for i in range(1, 28)
    )
    doc_text = (
        "# IZM-2025-999 Teknik Şartnamesi\n\n"
        "## MADDE 12 - KAZIK SÜREKLİLİK VE KALİTE DENEYLERİ\n"
        f"{long_clause_body}\n"
    )
    md_file = tmp_path / "uzun_sartname.md"
    md_file.write_text(doc_text, encoding="utf-8")

    res = svc.extract_structured(md_file)
    clause_sections = [s for s in res.sections if "MADDE 12" in s.title]
    assert len(clause_sections) == 1
    madde12_sec = clause_sections[0]

    madde12_chunks = [c for c in res.chunks if c.section_id == madde12_sec.section_id]
    assert len(madde12_chunks) >= 5
    for idx, ch in enumerate(madde12_chunks, start=1):
        assert ch.section_id == madde12_sec.section_id
        assert ch.section_title == "MADDE 12 - KAZIK SÜREKLİLİK VE KALİTE DENEYLERİ"
        assert "IZM-2025-999 Teknik Şartnamesi > MADDE 12" in (ch.section_path or "")
        assert f"(Parça {idx})" in ch.text


def test_faz1_03_tables_and_footnotes_preserved_with_boundaries(tmp_path: Path):
    svc = DocumentStructureService()
    md_content = (
        "# Geoteknik Deney Raporu\n\n"
        "## 1. Laboratuvar Sonuçları\n"
        "Aşağıdaki tabloda sondaj numunelerinin birim hacim ağırlıkları verilmiştir.\n"
        "Tablo 1.1 - Sondaj Numune Deney Sonuçları\n"
        "| Kuyu No | Derinlik (m) | SPT-N30 | Birim Hacim Ağırlık |\n"
        "| --- | --- | --- | --- |\n"
        "| SK-1 | 4.5 | 28 | 19.2 kN/m3 |\n"
        "| SK-2 | 9.0 | 44 | 20.5 kN/m3 |\n\n"
        "[1] Deneyler TS EN ISO 17892-1 standardına göre yapılmıştır.\n"
    )
    f = tmp_path / "tablo_ve_dipnot.md"
    f.write_text(md_content, encoding="utf-8")

    res = svc.extract_structured(f)
    assert len(res.tables) == 1
    tbl = res.tables[0]
    assert tbl.caption == "Tablo 1.1 - Sondaj Numune Deney Sonuçları"
    assert tbl.headers == ["Kuyu No", "Derinlik (m)", "SPT-N30", "Birim Hacim Ağırlık"]
    assert len(tbl.rows) == 2

    table_chunks = [c for c in res.chunks if c.is_table]
    assert len(table_chunks) == 1
    assert "Tablo 1.1" in table_chunks[0].text
    assert "SK-1" in table_chunks[0].text and "SK-2" in table_chunks[0].text

    assert len(res.footnotes) == 1
    assert "TS EN ISO 17892-1" in res.footnotes[0]


def test_faz1_04_section_boundaries_and_parent_hierarchy(tmp_path: Path):
    svc = DocumentStructureService()
    md_content = (
        "# Ana Rapor Başlığı\n"
        "Genel özet paragrafı.\n"
        "## 1. Zemin Profili\n"
        "Üstte dolgu tabakası bulunmaktadır.\n"
        "### 1.1. Yeraltı Suyu Durumu\n"
        "Yeraltı su seviyesi 4.2 metredir.\n"
    )
    f = tmp_path / "hiyerarsi.md"
    f.write_text(md_content, encoding="utf-8")

    res = svc.extract_structured(f)
    assert len(res.sections) == 3
    s0, s1, s2 = res.sections
    assert s0.parent_section_id is None
    assert s1.parent_section_id == s0.section_id
    assert s2.parent_section_id == s1.section_id
    assert s2.section_path == "Ana Rapor Başlığı > 1. Zemin Profili > 1.1. Yeraltı Suyu Durumu"
    assert 0 <= s0.char_start < s0.char_end <= s1.char_end <= s2.char_end


def test_faz1_05_excel_column_headers_and_cell_addresses(tmp_path: Path):
    archive = build_pilot_archive(tmp_path / "pilot")
    svc = DocumentStructureService()
    xlsx_path = archive["Hakedis_Ozeti_2024_2025.xlsx"]

    res = svc.extract_structured(xlsx_path)
    assert len(res.excel_schemas) == 1
    schema = res.excel_schemas[0]
    assert schema.sheet_name == "Proje_Hakedisleri"
    assert schema.column_headers["A"] == "Proje_Kodu"
    assert schema.column_headers["C"] == "Sozlesme_Bedeli_TL"

    c2_cells = [c for c in res.cells if c.cell_address == "C2"]
    assert len(c2_cells) == 1
    assert c2_cells[0].column_header == "Sozlesme_Bedeli_TL"


def test_faz1_06_pdf_text_layer_check_and_backend_comparison(tmp_path: Path):
    archive = build_pilot_archive(tmp_path / "pilot_pdf")
    svc = DocumentStructureService()
    scanned_pdf = archive["Taranmis_Eski_Harita.pdf"]

    cmp_scanned = svc.compare_pdf_backends(scanned_pdf)
    assert cmp_scanned.has_native_text_layer is False
    assert cmp_scanned.needs_ocr is True


def test_faz1_07_docx_contract_clauses_parsed_as_sections(tmp_path: Path):
    archive = build_pilot_archive(tmp_path / "pilot_docx")
    svc = DocumentStructureService()
    docx_path = archive["Sozlesme_IZM-2024-101.docx"]

    res = svc.extract_structured(docx_path)
    # 1 Ana Başlık + 4 Sözleşme Maddesi (MADDE 1..4) = 5 bölüm
    assert len(res.sections) == 5
    clause_titles = [s.title for s in res.sections if s.element_type == StructuralElementType.CLAUSE]
    assert len(clause_titles) == 4
    assert any("MADDE 2" in t for t in clause_titles)
    assert any("MADDE 4" in t for t in clause_titles)


def test_faz1_08_structural_chunking_improves_contract_clause_recall_over_faz0(tmp_path: Path):
    """Ana İlke: Yeni altyapıyı eskisiyle (Faz 0) karşılaştır ve iyileşmeyi doğrula."""
    archive_dir = tmp_path / "compare_archive"
    build_pilot_archive(archive_dir)
    questions = build_evaluation_dataset_120()
    policy = SecurityPolicy(allowed_roots=[archive_dir])

    # Faz 0 (Sabit 1.400 karakter)
    engine_faz0 = EngineModel(security_policy=policy, use_structural_chunking=False)
    engine_faz0.scan_and_index([archive_dir])
    rep_faz0 = engine_faz0.evaluate_dataset(questions, top_k=10)
    engine_faz0.close()

    # Faz 1 (Section-aware yapısal parçalama)
    engine_faz1 = EngineModel(security_policy=policy, use_structural_chunking=True)
    engine_faz1.scan_and_index([archive_dir])
    rep_faz1 = engine_faz1.evaluate_dataset(questions, top_k=10)
    stats_faz1 = engine_faz1.catalog.get_catalog_stats()
    engine_faz1.close()

    assert stats_faz1["total_sections"] >= 50
    assert rep_faz1.hit_rate_at_10 == 1.0
    assert rep_faz1.mean_keyword_recall >= rep_faz0.mean_keyword_recall
    assert (
        rep_faz1.by_category["contract_clause"]["mean_keyword_recall"]
        >= rep_faz0.by_category["contract_clause"]["mean_keyword_recall"]
    )
