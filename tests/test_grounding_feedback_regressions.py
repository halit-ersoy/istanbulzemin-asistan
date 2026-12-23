"""Grounding doğrulama geri bildirim regresyon testleri (Grup 20, Grup 17 msg 291 ve ':' etiketli ondalıklar)."""

from __future__ import annotations

from services.answer_validation import (
    _extract_significant_numbers,
    _strip_citation_and_section_ordinals,
    detect_contradicted_missing_info_claims,
    detect_entity_amount_mismatches,
    unsupported_numbers,
    verify_answer_claims,
)


def test_group20_same_sentence_kitap1_and_tax_law_no_mismatch() -> None:
    """Grup 20 (msg 393): Aynı cümlede `Kitap1.xlsx` ve `193 sayılı ... 103. maddesinde` uyuşmazlık üretmemeli."""
    evs = [
        {
            "doc_id": 1009,
            "file_name": "Kitap1.xlsx",
            "text": "Hesap (A986): 2023-11-09 | Alıcı: Enes Halim Alkan | Tutar: -3000 TL | Bakiye: 3002.08",
        },
        {
            "doc_id": 2050,
            "file_name": "gelir_vergisi_ozet.pdf",
            "text": "193 sayılı Gelir Vergisi Kanunu'nun 103. maddesinde ücret gelirleri tarifesi düzenlenmiştir.",
        },
        {
            "doc_id": 2051,
            "file_name": "vergi_notu.pdf",
            "text": "Gelir Vergisi Kanunu referans kodu 193 ve dilim oranı %15 olarak uygulanır.",
        },
    ]
    answer = (
        "Yüklemiş olduğunuz `Kitap1.xlsx` dosyasındaki banka hareketlerine ilişkin veriler, "
        "193 sayılı Gelir Vergisi Kanunu'nun (GVK) 103. maddesinde yer alan %15 vergi dilimi "
        "kapsamına girmemektedir. Dosyada Enes Halim Alkan hesabına -3.000 TL işlem görülmektedir."
    )
    assert detect_entity_amount_mismatches(answer, evs) == []
    rep = verify_answer_claims(answer, evs, knowledge_type="archive", question="Gelir vergisi oranı nedir?")
    assert rep.semantic_verified is True
    assert rep.verified is True


def test_group17_msg291_inline_email_header_same_line_no_false_contradiction() -> None:
    """Grup 17 (msg 291): Tek satır birleşik e-posta üstbilgisindeki tarih/saat ve konu sözcüğü çelişki üretmemeli."""
    q_mail = "Tema Sigorta TSS teklifi var mı?"
    ans_mail = "Arşivdeki e-postalarda Tema Sigorta'ya ait bir TSS teklifi bulunmamaktadır."
    ev_mail_inline = [
        {
            "source_type": "email",
            "doc_id": 291,
            "file_name": "Tema Sigorta Mail.eml",
            "text": (
                "Özet: …Gönderen: bilgi@temasigorta.example "
                "Gönderildi: 20 Temmuz 2026 Pazartesi 12:25 "
                "Kime: ik@istanbulzemin.example "
                "Konu: Tema Sigorta Teklif Görüşmesi\n"
                "Merhaba, ön görüşme talebimizi iletiriz."
            ),
        }
    ]
    assert detect_contradicted_missing_info_claims(ans_mail, ev_mail_inline, q_mail) == []

    ev_mail_inline_with_ref = [
        {
            "source_type": "email",
            "doc_id": 291,
            "file_name": "Tema Sigorta Mail.eml",
            "text": (
                "Özet: …Gönderen: bilgi@temasigorta.example "
                "Gönderildi: 20 Temmuz 2026 Pazartesi 12:25 "
                "Kime: ik@istanbulzemin.example "
                "Konu: Tema Sigorta Teklif Görüşmesi (Talep 45)"
            ),
        }
    ]
    assert detect_contradicted_missing_info_claims(ans_mail, ev_mail_inline_with_ref, q_mail) == []


def test_colon_labeled_decimals_preserved_while_section_ordinals_stripped() -> None:
    """`:` sonrası etiketli ondalık tutar/ölçümler korunmalı; gerçek noktasız madde başlıkları yine temizlenmeli."""
    for labeled_text in ("Tutar: 12.50 Lira", "Süre: 12.50 Gün", "Dayanım: 12.50 MPa"):
        assert _extract_significant_numbers(labeled_text) == ["12.5"]
        assert unsupported_numbers(labeled_text, "Kaynakta herhangi bir değer yok.") == ["12.50"]

    assert _extract_significant_numbers("33.05 Mali Sigortalar ve Teminatlar") == []
    assert _extract_significant_numbers("Sözleşme > 33.05 Mali Sigortalar") == []
    cleaned = _strip_citation_and_section_ordinals("33.05 Mali Sigortalar\n> 12.04 Teminat Hükümleri")
    assert "33.05" not in cleaned
    assert "12.04" not in cleaned
