"""Arşiv yolu daraltma, HQ/şantiye ayrımı, eksik Path/çelişki ve mutlak yokluk koruması regresyon testleri."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from models.schemas import StructuralElementType
from services.answer_validation import (
    detect_contradicted_missing_info_claims,
    prune_supporting_citations,
    verify_answer_claims,
)
from services.document_structure_service import DocumentStructureService
from services.response_contract import enrich_citations


def test_prune_citations_ignores_root_temp_path_and_filters_hq_and_offsite(tmp_path: Path):
    """Mutlak kök/tmp_path klasör adındaki belirteçler farklı şantiye veya HQ-only belgeleri yanlışlıkla tutmamalı."""
    q_fuel = "Tersane İstanbul motorin kayıtlarını listele"
    ans_fuel = "Tersane İstanbul şantiyesi 2026 motorin ikmali 4200 litre ve 185.000 TL olarak gerçekleşmiştir."
    fuel_cits = [
        {
            "doc_id": 101,
            "file_name": "Beykoz_Mazot.xlsx",
            "file_path": "C:/Users/tester/AppData/Local/Temp/pytest-of-tester/pytest-0/test_group26_tersane_motorin_ta0/archive/Projeler/Beykoz/Mazot/Beykoz_Mazot.xlsx",
            "snippet": "Beykoz şantiyesi mazot takip tablosu: 1200 litre.",
            "source_type": "archive",
        },
        {
            "doc_id": 102,
            "file_name": "Vadi_Mazot.xlsx",
            "file_path": "C:/Users/tester/AppData/Local/Temp/pytest-of-tester/pytest-0/test_group26_tersane_motorin_ta0/archive/Projeler/Vadi İstanbul/Vadi_Mazot.xlsx",
            "snippet": "Vadi İstanbul şantiyesi mazot giderleri: 900 litre.",
            "source_type": "archive",
        },
        {
            "doc_id": 103,
            "file_name": "Tersane_Motorin_2026.xlsx",
            "file_path": "C:/Users/tester/AppData/Local/Temp/pytest-of-tester/pytest-0/test_group26_tersane_motorin_ta0/archive/Projeler/Tersane İstanbul/Motorin/Tersane_Motorin_2026.xlsx",
            "snippet": "Tersane İstanbul şantiyesi 2026 motorin ikmal ve yakıt giderleri: 4200 litre, 185.000 TL.",
            "source_type": "archive",
        },
    ]
    fuel_evs = [
        {"doc_id": c["doc_id"], "file_name": c["file_name"], "file_path": c["file_path"], "text": c["snippet"]}
        for c in fuel_cits
    ]
    pruned_fuel = prune_supporting_citations(q_fuel, ans_fuel, fuel_cits, fuel_evs)
    assert [c["doc_id"] for c in pruned_fuel] == [103]

    # Genel şantiye sorgusunda (belirli şantiye adı yoksa) mevcut şantiye kayıtları yanlışlıkla budanmamalı
    q_general = "Şantiyelerdeki motorin giderleri nelerdir?"
    ans_general = (
        "Beykoz şantiyesinde 1200 litre mazot, Tersane İstanbul şantiyesinde ise 4200 litre (185.000 TL) motorin kaydı vardır."
    )
    pruned_general = prune_supporting_citations(
        q_general,
        ans_general,
        [fuel_cits[0], fuel_cits[2]],
        [fuel_evs[0], fuel_evs[2]],
    )
    assert [c["doc_id"] for c in pruned_general] == [101, 103]

    # Bağcılar HQ-only filtrelemesi üst dizinde 'bagcilar' geçse bile merkez adresi altbilgisini elemeli
    hq_text = (
        "Vadi İstanbul Konut Projesi Zemin İyileştirme Teklifi\n"
        "İstanbul Zemin Mühendislik Ltd. Şti.\n"
        "Mahmutbey Mh. 2471 Sk. No:18\n"
        "Tel: (212) 471 55 44 (pbx) Fax: (212) 471 55 45\n"
        "Bağcılar / İSTANBUL"
    )
    talu_text = "Bağcılar - Talu Tekstil şantiyesi saha teslim tutanağı."
    hq_cits = [
        {
            "doc_id": 201,
            "file_name": "Vadi_Teklif.pdf",
            "file_path": "C:/Users/tester/AppData/Local/Temp/pytest-of-tester/pytest-0/test_bagcilar_hq_filter0/archive/Teklifler/Vadi_Teklif.pdf",
            "snippet": hq_text,
            "source_type": "archive",
        },
        {
            "doc_id": 202,
            "file_name": "Saha_Teslim.pdf",
            "file_path": "C:/Users/tester/AppData/Local/Temp/pytest-of-tester/pytest-0/test_bagcilar_hq_filter0/archive/Projeler/Bağcılar - Talu Tekstil/Saha_Teslim.pdf",
            "snippet": talu_text,
            "source_type": "archive",
        },
    ]
    hq_evs = [
        {"doc_id": c["doc_id"], "file_name": c["file_name"], "file_path": c["file_path"], "text": c["snippet"]}
        for c in hq_cits
    ]
    pruned_hq = prune_supporting_citations(
        "Bağcılar'daki şantiyeleri listele",
        "Bağcılar'da Talu Tekstil şantiyesi bulunmaktadır.",
        hq_cits,
        hq_evs,
    )
    assert [c["doc_id"] for c in pruned_hq] == [202]


def test_disclaimer_missing_info_invoice_chunk_dedup_and_absence_guard():
    """Path importu, fatura üstbilgi parçalama/budama, SHA-256 tekilleştirme ve kısmi tarama yokluk koruması."""
    dss = DocumentStructureService()
    assert dss.classify_line("MAHMUTBEY MAHALLESİ 2471 SOKAK NO 18")[0] == StructuralElementType.PARAGRAPH
    assert dss.classify_line("GÜNEŞLİ VERGİ DAİRESİ")[0] == StructuralElementType.PARAGRAPH

    inv1_addr = "Mahmutbey Mahallesi 2471.Sokak No:"
    inv1_body = "Bilce Tekstil Hakediş Faturası GIB2021000000002 — Ödenecek Tutar: 429.055,67 TL"
    inv2_body = "Bilce Tekstil Hakediş Faturası GIB2021000000004 — Ödenecek Tutar: 77.230,02 TL"
    evs = [
        {"doc_id": 2613, "chunk_index": 0, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "text": inv1_addr},
        {"doc_id": 2613, "chunk_index": 1, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "text": inv1_body},
        {"doc_id": 2616, "chunk_index": 1, "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf", "text": inv2_body},
    ]
    ans = (
        "Bilce Tekstil hakediş faturaları:\n"
        "- GIB2021000000002 29.03.21 Koçaslan.pdf: 429.055,67 TL\n"
        "- GIB2021000000004 12.04.21 Koçaslan.pdf: 77.230,02 TL\n"
        "Toplam hakediş tutarı 506.285,69 TL'dir. Bu iki fatura dışında başka bir hakediş faturası bulunmamaktadır."
    )
    assert detect_contradicted_missing_info_claims(ans, evs, "Bilce Tekstil hakediş toplamı nedir?") == []

    cits = [
        {"doc_id": 2613, "chunk_index": 0, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "snippet": inv1_addr, "source_type": "archive"},
        {"doc_id": 2613, "chunk_index": 1, "file_name": "GIB2021000000002 29.03.21 Koçaslan.pdf", "snippet": inv1_body, "source_type": "archive"},
        {"doc_id": 2616, "chunk_index": 1, "file_name": "GIB2021000000004 12.04.21 Koçaslan.pdf", "snippet": inv2_body, "source_type": "archive"},
    ]
    pruned = prune_supporting_citations("Bilce Tekstil hakediş toplamı nedir?", ans, cits, evs)
    assert {(c["doc_id"], c["chunk_index"]) for c in pruned} == {(2613, 1), (2616, 1)}

    # SHA-256 tekilleştirme farklı doc_id kopyalarını duplicate_locations altında birleştirmeli
    dup_sha = hashlib.sha256(b"ozdes-belge").hexdigest()
    dup_cits: list[dict[str, Any]] = [
        {"doc_id": 10, "chunk_index": 0, "sha256": dup_sha, "file_name": "Belge.pdf", "file_path": "KlasorA/Belge.pdf", "snippet": "Ortak metin", "source_type": "archive"},
        {"doc_id": 11, "chunk_index": 0, "sha256": dup_sha, "file_name": "Belge.pdf", "file_path": "KlasorB/Belge.pdf", "snippet": "Ortak metin", "source_type": "archive"},
    ]
    enriched = enrich_citations(dup_cits)
    assert len(enriched) == 1
    assert enriched[0]["doc_id"] == 10
    assert [d["doc_id"] for d in enriched[0].get("duplicate_locations", [])] == [11]

    # Konu dışı/kısa ihale formu kanıtıyla mutlak yokluk iddiası verified=False dönmeli
    rep_short = verify_answer_claims(
        "Hasan Yazar davasına ilişkin bilirkişi raporu arşivde bulunmamaktadır.",
        [
            {
                "source_type": "archive",
                "doc_id": 8267,
                "file_name": "teklif sahibinin dava geçmişi.docx",
                "file_path": "İhale/teklif sahibinin dava geçmişi.docx",
                "text": "Form No.2: Teklif sahibinin dava geçmişi — Hasan Yazar.",
            }
        ],
        question="Hasan Yazar davasında bilirkişi raporu düzenlendi mi?",
    )
    assert rep_short.verified is False
    assert rep_short.semantic_verified is False

    rep_incomplete = verify_answer_claims(
        "İstenen belge arşivde bulunmamaktadır.",
        [{"source_type": "archive", "doc_id": 1, "file_name": "ornek.pdf", "text": "Farklı proje içeriği."}],
        question="Artı Beton faturası var mı?",
        search_incomplete=True,
    )
    assert rep_incomplete.verified is False
    assert rep_incomplete.semantic_verified is False
