"""Doğrulama katmanı: sayısal dayanak, varlık-tutar eşleşmesi ve koşul/kutupluluk kontrolü."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import AbstractSet, Any, Optional, Sequence

_NUMBER = re.compile(r"(?<!\w)\d+(?:[.,]\d+)*(?!\w)")

_TR_FOLD_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def _fold_tr(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return stripped.translate(_TR_FOLD_MAP).lower()


def _num_variants(token: str) -> set[str]:
    result = {token}
    # Türkçe binlik ayraçlı tam sayılar (10.000, 100.000) veya İngilizce (10,000) asla 10 / 100 ondalığına indirgenmez.
    if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", token):
        plain = token.replace(".", "")
        result.add(plain)
        return result
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", token):
        plain = token.replace(",", "")
        result.add(plain)
        return result
    if re.fullmatch(r"[1-9]\d{0,2}(?:[.,]\d{3})+", token):
        result.add(token.replace(".", "").replace(",", ""))
    if "." in token and "," in token:
        decimal_mark = "." if token.rfind(".") > token.rfind(",") else ","
        grouping_mark = "," if decimal_mark == "." else "."
        token = token.replace(grouping_mark, "").replace(decimal_mark, ".")
    else:
        token = token.replace(",", ".")
    try:
        result.add(str(Decimal(token).normalize()))
    except InvalidOperation:
        pass
    return result


def _canonical_num(token: str) -> Optional[str]:
    cleaned = token.strip()
    if not cleaned:
        return None
    if re.fullmatch(r"[1-9]\d{0,2}(?:[.,]\d{3})+", cleaned):
        cleaned = cleaned.replace(".", "").replace(",", "")
    elif "." in cleaned and "," in cleaned:
        decimal_mark = "." if cleaned.rfind(".") > cleaned.rfind(",") else ","
        grouping_mark = "," if decimal_mark == "." else "."
        cleaned = cleaned.replace(grouping_mark, "").replace(decimal_mark, ".")
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        d = Decimal(cleaned).normalize()
        txt = format(d, "f")
        if "." in txt:
            txt = txt.rstrip("0").rstrip(".")
        return txt
    except InvalidOperation:
        return None


def _strip_citation_and_section_ordinals(text: str, *, include_section_keywords: bool = False) -> str:
    """Atıf indekslerini ([1], [1, 2]), liste/başlık sıra numaralarını ve çok parçalı bölüm numaralarını ayıklar."""
    out = re.sub(r"\[\s*\d+(?:\s*[-,–]\s*\d+)*\s*]", "", text or "")
    # Satır veya tablo hücresi başındaki liste / başlık / bölüm numaraları (ör. "5.5. Bentonit", "### 2. Başlık", "1.2.3)")
    out = re.sub(
        r"(?:(?<=^)|(?<=[\n|]))\s*(?:[-*•]\s+)?(?:#{1,6}\s+)?(?:\*{1,2})?\d+(?:\.\d+)*[.)]\s+",
        " ",
        out,
    )
    # Satır, tablo hücresi veya breadcrumb başındaki noktasız 2+ parçalı madde/bölüm başlıkları (ör. "33.05 Mali Sigortalar")
    out = re.sub(
        r"(?:(?<=^)|(?<=[\n|>·]))\s*(?:[-*•]\s+)?(?:#{1,6}\s+)?(?:\*{1,2})?\d{1,3}\.\d{1,2}(?:\.\d{1,2})*(?=\s+(?!(?:TL|TRY|USD|EUR|GBP|CHF|KG|GR|CM|MM|KM|LT|MT|MPa|MPA|kPa|KPA|kN|KN|kNm|KNM|TON|Ton|ADET|Adet|LİRA|LIRA|Lira|GÜN|GUN|Gün|Gun|SAAT|Saat|METRE|Metre|LİTRE|LITRE|Litre|PORSİYON|PORSIYON|Porsiyon|MİLYON|MILYON|Milyon|MİLYAR|MILYAR|Milyar|BİN|BIN|Bin)\b)[A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ]+)",
        " ",
        out,
    )
    # Üç veya daha fazla parçalı bölüm numaraları (ör. 4.2.1, 5.5.2.1)
    out = re.sub(r"(?<![\w.,/-])\d+(?:\.\d+){2,}\.?(?![\w.,/-])", " ", out)
    # Metin içi nokta bitişli bölüm numarası (ör. "... altında 5.5. Bentonit Çamuru ...")
    out = re.sub(r"(?<![\w.,/-])\d{1,2}\.\d{1,2}\.(?=\s+[A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ]+)", " ", out)
    # Segment/satır veya breadcrumb sonundaki bölüm numaraları (ör. "> 1.2.", "Bölüm 1.2.")
    out = re.sub(
        r"(?:(?<=[>·:])\s*\d+(?:\.\d+)+\.|(?:(?<=^)|(?<=[\s|]))\d{1,3}(?:\.\d{1,2})+\.)(?=\s|$)",
        " ",
        out,
    )
    if include_section_keywords:
        out = re.sub(
            r"\b(?:Madde|Bölüm|Bolum|Fıkra|Fikra|Bent|Kısım|Kisim|Ek|Tablo|Şekil|Sekil|Sayfa|S\.)\s*\d+(?:[./-]\d+)*\.?\b",
            " ",
            out,
            flags=re.IGNORECASE,
        )
        out = re.sub(r"\b\d{1,5}\s+say[ıi]l[ıi]\b", " ", out, flags=re.IGNORECASE)
        out = re.sub(
            r"\b\d+(?:\.\d+)*\.\s*(?:madde\w*|f[ıi]kra\w*|bent\w*|b[oö]l[uü]m\w*)\b",
            " ",
            out,
            flags=re.IGNORECASE,
        )
    return out


def _calculation_allowed_tokens(calculations: Optional[Sequence[Any]]) -> set[str]:
    allowed: set[str] = set()
    if not calculations:
        return allowed
    for calc in calculations:
        if not isinstance(calc, dict):
            continue
        if calc.get("verified", True) is False:
            continue
        for key in ("result", "result_value", "formatted_result", "expression"):
            val = calc.get(key)
            if val is not None:
                for tok in _NUMBER.findall(str(val)):
                    allowed.update(_num_variants(tok))
        for op in calc.get("operands") or []:
            for tok in _NUMBER.findall(str(op)):
                allowed.update(_num_variants(tok))
    return allowed


def unsupported_numbers(
    answer: str,
    source: str,
    calculations: Optional[Sequence[dict[str, Any]]] = None,
) -> list[str]:
    # Liste, başlık, bölüm numaraları (ör. "5.5. Bentonit") ve atıf indeksleri ([1], [1, 2]) ayrıştırılır;
    # gerçek tarihler, para tutarları, ondalıklar ve birimli teknik değerler sıkı biçimde denetlenir.
    answer = _strip_citation_and_section_ordinals(answer, include_section_keywords=False)

    allowed = set()
    for token in _NUMBER.findall(source):
        allowed.update(_num_variants(token))
    allowed.update(_calculation_allowed_tokens(calculations))

    # Tablo/formlarda satırlara veya boşluklara bölünmüş rakam dizileri (ör. dikey yazılmış T.C. Kimlik / SGK Sicil No)
    for m in re.finditer(r"(?<![\w.,:/-])\d{1,7}(?:[ \t\r\n]+\d{1,7}){1,25}(?![\w.,:/-])", source):
        groups = re.findall(r"\d+", m.group(0))
        if 2 <= len(groups) <= 26:
            for i in range(len(groups)):
                for j in range(i + 2, len(groups) + 1):
                    allowed.add("".join(groups[i:j]))

    # Virgülle ayrılmış kanun/madde numaraları (ör. 5510,4857,5953,854ve) ve kelimeye bitişik rakamlar (ör. 13üncü)
    for m in re.finditer(r"(?<!\w)\d+(?:,\d+)+", source):
        raw_seq = m.group(0)
        if not re.fullmatch(r"\d{1,3}(?:,\d{3})+", raw_seq):
            for part in raw_seq.split(","):
                allowed.update(_num_variants(part))
    for num in re.findall(r"(?<!\d)(\d+)(?=[a-zA-ZçğıöşüÇĞİÖŞÜ])", source):
        allowed.update(_num_variants(num))
    for y, m, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", source):
        allowed.update({
            f"{d}.{m}.{y}", f"{int(d)}.{int(m)}.{y}", f"{d}/{m}/{y}", f"{y}.{m}.{d}",
            y, m, str(int(m)), d, str(int(d)),
        })
    for y, m in re.findall(r"(?<![A-Za-z0-9])((?:19|20)\d{2})[-_./](0[1-9]|1[0-2])(?![0-9])", source):
        allowed.update({y, m, str(int(m)), f"{y}-{m}", f"{m}.{y}", f"{m}/{y}"})
    for d, m, y in re.findall(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", source):
        allowed.update({
            f"{int(d):02d}.{int(m):02d}.{y}", f"{int(d)}.{int(m)}.{y}",
            f"{int(d):02d}/{int(m):02d}/{y}", f"{y}-{int(m):02d}-{int(d):02d}",
            y, m, str(int(m)), d, str(int(d)),
        })
    # Türkçe '85 bin', '2,5 milyon' gibi ölçekli sayı ifadeleri, tam karşılığı (85000, 2500000) kaynakta varsa desteklenmiş sayılır.
    scaled_grounded_spans: list[tuple[int, int]] = []
    scale_factors = {"bin": Decimal("1000"), "milyon": Decimal("1000000"), "milyar": Decimal("1000000000")}
    for sm in re.finditer(r"(?<!\w)(\d+(?:[.,]\d+)?)\s+(bin|milyon|milyar)\b", answer, re.IGNORECASE):
        base_canon = _canonical_num(sm.group(1))
        factor = scale_factors.get(sm.group(2).lower())
        if base_canon and factor is not None:
            try:
                scaled_val = (Decimal(base_canon) * factor).normalize()
                scaled_txt = format(scaled_val, "f")
                if "." in scaled_txt:
                    scaled_txt = scaled_txt.rstrip("0").rstrip(".")
                if _num_variants(scaled_txt) & allowed:
                    scaled_grounded_spans.append((sm.start(1), sm.end(1)))
            except InvalidOperation:
                pass

    bad_numbers: set[str] = set()
    for nm in _NUMBER.finditer(answer):
        if any(nm.start() >= s and nm.end() <= e for s, e in scaled_grounded_spans):
            continue
        tok = nm.group(0)
        if not (_num_variants(tok) & allowed):
            bad_numbers.add(tok)
    return sorted(bad_numbers)


def require_numeric_grounding(
    answer: str,
    source: str,
    calculations: Optional[Sequence[dict[str, Any]]] = None,
) -> None:
    if unsupported_numbers(answer, source, calculations=calculations):
        raise ValueError("Model yanıtında kaynakta bulunmayan sayısal iddia var; analiz kaydedilmedi.")


_ENTITY_STOPWORDS = {
    "tutar", "bedel", "toplam", "fark", "madde", "sayfa", "belge", "tarih", "sira",
    "sonuc", "not", "kayit", "ozet", "kategori", "miktar", "maas", "borc", "proje",
    "sozlesme", "hakkinda", "turkiye", "istanbul", "ankara", "istanbulzemin", "arsiv",
    "rapor", "tablo", "bolum", "ozeti", "durum", "aktif", "pasif", "genel", "bilgi",
    "bilgisi", "tc", "kimlik", "numarasi", "no", "sayisi", "adi", "soyadi", "gorev",
    "vergi", "sgk", "sicil", "is", "ise", "giris", "ayrilis", "izin", "ceza", "oran",
    "orani", "ornek", "sablon", "ek", "liste", "listesi", "kaynak", "dayanak",
    "girisi", "cikisi", "baslik", "telefon", "tel", "fax", "faks", "eposta", "posta",
    "adres", "iletisim", "web", "http", "https", "www", "parca", "calisma", "sayfasi",
    "sutunlari", "satir", "sutun", "dokuman", "dosya", "bolumu", "kisimi", "ekler",
    "ekleri", "icindekiler", "tanimlar", "kapsam", "amac",
    "kart", "limit", "limiti", "bakiye", "devreden", "devir", "harcama", "harcamalar",
    "harcamalariniz", "faiz", "ucret", "ucretler", "kesinti", "kesintiler", "odeme",
    "odemeler", "odemeleriniz", "donem", "borc", "borcu", "asgari", "hesap", "ekstre",
    "iban", "sube", "islem", "islemin", "islemler", "onceki", "aydan", "kdv", "matrah",
    "tevkifat", "personel", "amir", "kefil", "net", "brut", "aylik", "para", "birimi",
    "doviz",
    "cilt", "hane", "kutuk", "mah", "mahalle", "sok", "sokak", "cad", "cadde",
    "kapi", "daire", "bina", "pbx",
}

_PROPER_PHRASE_RE = re.compile(
    r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ0-9_-]{1,}(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ0-9_-]{1,}){1,4})\b"
)
_LABEL_PREFIX_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?([A-Za-zçğıöşüÇĞİÖŞÜ][A-Za-zçğıöşüÇĞİÖŞÜ0-9 _.-]{1,40}?)\s*[:|]\s*(.+)$"
)
_UNIT_NUMBER_RE = re.compile(
    r"(?<!\w)(\d+(?:[.,]\d+)*)\s*(?:tl|try|usd|eur|₺|\$|€|%|kg|gr|g|m|cm|mm|gun|gün|ay|yil|yıl|adet|porsiyon|saat)?(?!\w)",
    re.IGNORECASE,
)
_INLINE_ARITH_TERM_PAT = (
    r"(?:%\s*)?\d+(?:[.,]\d+)*(?:\s*(?:tl|try|usd|eur|₺|\$|€|%|kg|gr|g|m|cm|mm|gun|gün|ay|yil|yıl|adet|porsiyon|saat))?"
)
_INLINE_ARITH_CHAIN_RE = re.compile(
    rf"(?:\(\s*)*{_INLINE_ARITH_TERM_PAT}(?:\s*\))*"
    rf"(?:\s*(?:[+\-−×·*÷/]|[=≈])\s*(?:\(\s*)*{_INLINE_ARITH_TERM_PAT}(?:\s*\))*)+",
    re.IGNORECASE,
)
_FINANCIAL_FIELD_LABEL_RE = re.compile(
    r"\b(?:"
    r"tutar\w*|kesinti\w*|iskonto\w*|odenen\w*|odeme\w*|vergi\w*|matrah\w*|faiz\w*|oran\w*|"
    r"toplam\w*|fark\w*|bakiye\w*|kalem\w*|dilim\w*|istisna\w*|net|brut|anapara\w*|"
    r"borc\w*|alacak\w*|ucret\w*|maas\w*|sgk|prim\w*|bsmv|stopaj\w*|tevkifat\w*|kdv|"
    r"fatura\w*|komisyon\w*|masraf\w*|dekont\w*|vinov\w*|sayfa\w*|satir\w*|sutun\w*|"
    r"hakedis\w*|bedel\w*|fiyat\w*|miktar\w*|adet\w*|birim\w*|hesap\w*|donem\w*|"
    r"kumulatif\w*|damga|gelir|kurumlar|vade|duzenlenme|tahsil\w*|mahsup\w*|iade\w*|"
    r"dahil|haric|kalan|erken|maliyet\w*|gider\w*"
    r")\b"
)


def _norm_entity_key(raw: str) -> str:
    cleaned = _fold_tr(raw)
    cleaned = re.sub(r"['’](?:in|ın|un|ün|nin|nın|nun|nün|e|a|ye|ya|de|da|te|ta|den|dan|ten|tan)\b", "", cleaned)
    tokens = [t for t in re.findall(r"[a-z0-9]+", cleaned) if t not in _ENTITY_STOPWORDS and len(t) >= 2]
    return " ".join(tokens).strip()


def _extract_entities_from_segment(seg: str) -> list[tuple[str, str]]:
    clean_seg = (seg or "").strip()
    if re.match(r"^\[(?:Bölüm|Bolum|Çalışma Sayfası|Calisma Sayfasi|Tablo Sütunları|Tablo Sutunlari)\s*:", clean_seg, flags=re.IGNORECASE):
        return []
    # Numaralı teknik şartname/yöntem bölüm başlıkları (ör. "5. DELGİ İŞLERİ", "5.5. Bentonit Çamuru Kullanılması")
    if re.match(r"^\s*\d+(?:\.\d+)*[.)]?\s+[^:|\n]+$", clean_seg) and not re.search(r"[.:|]", re.sub(r"^\s*\d+(?:\.\d+)*[.)]?\s+", "", clean_seg)):
        return []
    found: list[tuple[str, str]] = []
    seen_keys: set[str] = set()
    for m in _PROPER_PHRASE_RE.finditer(clean_seg):
        raw = m.group(1).strip()
        key = _norm_entity_key(raw)
        if key and len(key) >= 4 and re.search(r"[a-z]", key) and key not in seen_keys:
            seen_keys.add(key)
            found.append((key, raw))
    lbl_m = _LABEL_PREFIX_RE.match(clean_seg)
    if lbl_m:
        raw_lbl = lbl_m.group(1).strip()
        key = _norm_entity_key(raw_lbl)
        if key and len(key) >= 3 and re.search(r"[a-z]", key) and key not in seen_keys:
            seen_keys.add(key)
            found.append((key, raw_lbl))
    return found


_WRITTEN_TR_DATE_RE = re.compile(
    r"\b\d{1,2}\s+(?:ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran|temmuz|ağustos|agustos|eylül|eylul|ekim|kasım|kasim|aralık|aralik)\s+\d{4}\b",
    re.IGNORECASE,
)


def _strip_written_dates(seg: str) -> str:
    return _WRITTEN_TR_DATE_RE.sub(" ", seg)


def _strip_structural_ordinals_and_dates(seg: str) -> str:
    cleaned = _strip_written_dates(seg)
    cleaned = _strip_citation_and_section_ordinals(cleaned, include_section_keywords=True)
    # Breadcrumb / citation / heading sonrası madde veya standart numaraları (ör. "> 706. EN 12620", "Sayfa 3 · 706. EN")
    cleaned = re.sub(r"(?<=[>·:])\s*\d+(?:\.\d+)*\.(?=\s+[A-ZÇĞİÖŞÜa-zçğıöşü])", " ", cleaned)
    cleaned = re.sub(r"(?<![\w.,/-])\d{1,4}\.(?=\s+[A-ZÇĞİÖŞÜ]{2,})", " ", cleaned)
    # Saat ifadeleri (ör. "12:25", "09:30:00")
    cleaned = re.sub(r"\b(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\b", " ", cleaned)
    # Nüfus/kütük/adres/sicil yapısal etiket numaraları (ör. "Cilt No: 7", "Hane No: 44", "Sok. No:18", "1541 Ada", "6 Parsel", "3 parselde")
    cleaned = re.sub(
        r"\b(?:Cilt|Hane|Kütük|Kutuk|Pafta|Ada|Parsel|Kapı|Kapi|Daire|Bina|Sıra|Sira|Blok|Kat|Sok\.?|Cad\.?|Ticaret\s+Sicil)(?:\s*No)?\s*[:.]?\s*\d+(?:[./-]\d+)*\.?\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b\d+(?:[./-]\d+)*\.?\s*(?:Ada|Parsel|Pafta|Cilt|Hane|Sokak|Cadde|Sok\.|Cad\.)\w*\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    # Standart ve telefon/faks numaraları (ör. "EN 12620", "TS 500", "212 285 39 89", "(212) 471 55 44", "471 55 44")
    cleaned = re.sub(r"\b(?:EN|TS|TSE|ISO|DIN|ASTM|IEC|API)\s+\d+(?:[-/]\d+)*\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?<!\w)(?:\+?\d{1,3}[\s-]+)?(?:\(?0?\d{3}\)?[\s.-]*)?\d{3}[\s.-]+\d{2}[\s.-]+\d{2}(?!\w)", " ", cleaned)
    cleaned = re.sub(r"\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b", " ", cleaned)
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", cleaned)
    cleaned = re.sub(
        r"\b[A-Za-zÇĞİÖŞÜçğıöşü0-9]*[A-Za-zÇĞİÖŞÜçğıöşü][A-Za-zÇĞİÖŞÜçğıöşü0-9]*(?:[-_][A-Za-zÇĞİÖŞÜçğıöşü0-9]+)+\b",
        " ",
        cleaned,
    )
    return cleaned


def _extract_significant_numbers(seg: str) -> list[str]:
    # Tarihler, atıf indeksleri, proje kodları ve bölüm/madde numaralarını çıkar; gerçek tutar ve birimleri tut
    cleaned = _strip_structural_ordinals_and_dates(seg)
    out: list[str] = []
    for m in _UNIT_NUMBER_RE.finditer(cleaned):
        raw_num = m.group(1)
        full_match = m.group(0).lower()
        has_unit = any(u in full_match for u in ("tl", "try", "usd", "eur", "₺", "$", "€", "%", "kg", "gun", "gün", "ay", "yil", "yıl", "adet"))
        canon = _canonical_num(raw_num)
        if canon is None:
            continue
        try:
            num_val = Decimal(canon)
        except InvalidOperation:
            continue
        # Ignore small bare ordinals/counts (1..20) and bare calendar years (1800..2100) unless paired with a unit/currency or decimals
        if not has_unit and "." not in canon and 0 <= num_val <= 20:
            continue
        if not has_unit and "." not in canon and 1800 <= num_val <= 2100:
            continue
        out.append(canon)
    return out


def detect_entity_amount_mismatches(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    calculations: Optional[Sequence[dict[str, Any]]] = None,
) -> list[str]:
    """Kanıttaki varlık/belge-tutar eşleştirmelerinin yanıtta birbirine karışıp karışmadığını denetler."""
    if not answer or not evidence_entries:
        return []

    entity_numbers: dict[str, set[str]] = {}
    entity_labels: dict[str, str] = {}
    number_owners: dict[str, set[str]] = {}
    doc_level_keys: set[str] = set()
    content_entity_keys: set[str] = set()
    entity_docs: dict[str, set[str]] = {}
    all_web_entries = all(str(e.get("source_type") or "") == "web" for e in evidence_entries)

    for entry_idx, entry in enumerate(evidence_entries):
        if entry.get("is_delegated_summary"):
            continue
        text = str(entry.get("text") or entry.get("content") or entry.get("snippet") or "")
        explicit_entity = str(entry.get("entity") or "").strip()
        file_name = str(entry.get("file_name") or "").strip()
        is_web_entry = str(entry.get("source_type") or "") == "web"
        doc_scope_id = str(entry.get("doc_id") or file_name or f"__entry_{entry_idx}")

        doc_entity_key = ""
        doc_entity_label = ""
        if explicit_entity:
            doc_entity_key = _norm_entity_key(explicit_entity)
            doc_entity_label = explicit_entity
        elif file_name and not is_web_entry:
            stem = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", file_name)
            stem_clean = re.sub(r"[_\-]+", " ", stem)
            cand_key = _norm_entity_key(stem_clean)
            if cand_key and len(cand_key) >= 4 and re.search(r"[a-z]", cand_key):
                doc_entity_key = cand_key
                doc_entity_label = stem_clean.strip()
        if doc_entity_key:
            doc_level_keys.add(doc_entity_key)
            entity_docs.setdefault(doc_entity_key, set()).add(doc_scope_id)

        segments = re.split(
            r"[\n\r;]+|(?<=[a-zçğıöşü]{2}[.!?])\s+(?=[A-ZÇĞİÖŞÜ])",
            text,
        )
        pending_heading_entities: list[tuple[str, str]] = []
        for seg in segments:
            s_clean = seg.strip()
            if not s_clean:
                continue
            ents = _extract_entities_from_segment(s_clean)
            nums = _extract_significant_numbers(_strip_written_dates(s_clean))
            for ek, el in ents:
                content_entity_keys.add(ek)
                entity_labels.setdefault(ek, el)
                entity_docs.setdefault(ek, set()).add(doc_scope_id)

            if doc_entity_key and nums and (len(ents) <= 1 or all(ek == doc_entity_key for ek, _ in ents)):
                entity_labels.setdefault(doc_entity_key, doc_entity_label)
                for n in nums:
                    entity_numbers.setdefault(doc_entity_key, set()).add(n)
                    number_owners.setdefault(n, set()).add(doc_entity_key)

            if ents and nums:
                # If a single segment/row mentions multiple entities, align entities and numbers in the same span space
                # and associate co-occurring entities within the same clause (after the preceding number).
                if len(ents) == 1:
                    ek, el = ents[0]
                    for n in nums:
                        entity_numbers.setdefault(ek, set()).add(n)
                        number_owners.setdefault(n, set()).add(ek)
                else:
                    cleaned_for_spans = _fold_tr(_strip_structural_ordinals_and_dates(_strip_written_dates(s_clean)))
                    ent_positions: list[tuple[int, str, str]] = []
                    for ek, el in ents:
                        pat = r"\b" + r"\s+".join(re.escape(part) for part in ek.split()) + r"\b"
                        matched_ek = False
                        for em in re.finditer(pat, cleaned_for_spans):
                            ent_positions.append((em.start(), ek, el))
                            matched_ek = True
                        if not matched_ek:
                            idx = cleaned_for_spans.find(ek)
                            if idx != -1:
                                ent_positions.append((idx, ek, el))
                    ent_positions.sort()
                    num_spans: list[tuple[int, int, str]] = []
                    for nm in _UNIT_NUMBER_RE.finditer(cleaned_for_spans):
                        cn = _canonical_num(nm.group(1))
                        if not cn or cn not in nums:
                            continue
                        num_spans.append((nm.start(), nm.end(), cn))
                    paired_any = False
                    for pos, _n_end, cn in num_spans:
                        ents_before = [(ep, ek, el) for ep, ek, el in ent_positions if ep <= pos]
                        if not ents_before:
                            continue
                        last_ent_pos = ents_before[-1][0]
                        prev_num_ends = [ne for _ns, ne, _ in num_spans if ne <= last_ent_pos]
                        cutoff = max(prev_num_ends) if prev_num_ends else -1
                        cluster_ents = [(ek, el) for ep, ek, el in ents_before if ep >= cutoff]
                        if not cluster_ents:
                            cluster_ents = [(ents_before[-1][1], ents_before[-1][2])]
                        for ek, el in cluster_ents:
                            entity_numbers.setdefault(ek, set()).add(cn)
                            number_owners.setdefault(cn, set()).add(ek)
                            paired_any = True
                    if not paired_any:
                        for n in nums:
                            pos = cleaned_for_spans.find(n)
                            chosen = None
                            for ep, ek, el in ent_positions:
                                if ep <= pos:
                                    chosen = (ek, el)
                            if chosen:
                                ek, el = chosen
                                entity_numbers.setdefault(ek, set()).add(n)
                                number_owners.setdefault(n, set()).add(ek)
                pending_heading_entities = []
            elif ents and not nums and not re.search(r"[.!?]\s*$", s_clean):
                # Yalnızca gerçek başlık/etiket satırındaki konu varlığını hemen sonraki sayısal satıra devret
                pending_heading_entities = list(ents)
            elif not ents and nums and pending_heading_entities:
                for ek, el in pending_heading_entities:
                    for n in nums:
                        entity_numbers.setdefault(ek, set()).add(n)
                        number_owners.setdefault(n, set()).add(ek)
                pending_heading_entities = []
            else:
                pending_heading_entities = []

    # Filter to entities with actual numbers; require >= 2 distinct entities whose number sets aren't identical
    active_entities = {ek: nums for ek, nums in entity_numbers.items() if nums}
    if len(active_entities) < 2:
        return []
    unique_num_sets = {frozenset(v) for v in active_entities.values()}
    if len(unique_num_sets) < 2:
        return []

    calc_nums: set[str] = set()
    for tok in _calculation_allowed_tokens(calculations):
        c = _canonical_num(tok)
        if c:
            calc_nums.add(c)

    # Scan answer line-by-line / sentence-by-sentence
    clean_answer = re.sub(r"\[\d+]", "", answer)
    answer_lines = clean_answer.splitlines()
    mismatches: list[str] = []
    seen_msgs: set[str] = set()

    for line in answer_lines:
        stripped = line.strip()
        if not stripped:
            continue
        # Strip markdown list markers/headings
        stripped = re.sub(r"^(?:[-*•]\s+|#{1,6}\s+|\d+[.)]\s+)", "", stripped)
        # Skip table separator rows
        if re.fullmatch(r"[\s|:-]+", stripped):
            continue
        raw_units = (
            [stripped]
            if stripped.startswith("|")
            else [
                u.strip()
                for u in re.split(
                    r"(?<!\bT\.C\.)(?<!\bNo\.)(?<!\bDr\.)(?<!\bAv\.)(?<!\bvb\.)(?<!\bvs\.)(?<!\bProf\.)(?<=[.!?])\s+|;",
                    stripped,
                    flags=re.IGNORECASE,
                )
                if u.strip()
            ]
        )
        units: list[str] = []
        for ru in raw_units:
            comma_parts = [p.strip() for p in re.split(r",\s+", ru) if p.strip()]
            if len(comma_parts) <= 1:
                units.append(ru)
                continue
            buf = comma_parts[0]
            for cp in comma_parts[1:]:
                if _extract_significant_numbers(buf):
                    units.append(buf)
                    buf = cp
                else:
                    buf = f"{buf}, {cp}"
            if buf:
                units.append(buf)

        for unit in units:
            folded_unit = _fold_tr(unit)
            if any(
                meta_kw in folded_unit
                for meta_kw in (
                    "yer almamaktadir",
                    "bulunmamaktadir",
                    "okunamamistir",
                    "arsiv aramasinda donen",
                    "mevcut arac sonuclarinda",
                    "dogrulanamamistir",
                    "butcesi doldugu",
                )
            ):
                continue
            is_aggregate_clause = any(w in folded_unit for w in ("toplam", "fark", "ikisinin", "birlikte", "genel toplam"))

            # Ters tırnaklı ve uzantılı referans dosya adlarını ent_spans taramasından önce maskele (Kitap1.xlsx vb.)
            unit_masked_for_ents = re.sub(
                r"`[^`\n]+\.(?:pdf|xlsx|xls|docx|doc|csv|txt|png|jpe?g)`",
                lambda m: " " * len(m.group(0)),
                unit,
                flags=re.IGNORECASE,
            )
            unit_masked_for_ents = re.sub(
                r"(?<!\w)[A-Za-zÇĞİÖŞÜçğıöşü0-9_.-]+\.(?:pdf|xlsx|xls|docx|doc|csv|txt|png|jpe?g)\b",
                lambda m: " " * len(m.group(0)),
                unit_masked_for_ents,
                flags=re.IGNORECASE,
            )
            unit_masked = re.sub(
                r"[^,\n`;()\[\]]{1,120}\.(?:pdf|xlsx|xls|docx|doc|csv)\b",
                lambda m: " " * len(m.group(0)),
                unit_masked_for_ents,
                flags=re.IGNORECASE,
            )
            unit_for_ents = _fold_tr(_strip_structural_ordinals_and_dates(_strip_written_dates(unit_masked_for_ents)))
            # Locate all known entity occurrences in this unit (after filename & structural stripping)
            ent_spans: list[tuple[int, str]] = []
            for ek in active_entities:
                # Match whole tokens of the entity key in unit_for_ents
                pat = r"\b" + r"\s+".join(re.escape(part) for part in ek.split()) + r"(?:['’]?[a-z]+)?\b"
                for m in re.finditer(pat, unit_for_ents):
                    ent_spans.append((m.start(), ek))
            if not ent_spans:
                continue
            ent_spans.sort(key=lambda x: x[0])

            # Locate all significant numbers in this unit with positions
            unit_for_nums = _strip_structural_ordinals_and_dates(_strip_written_dates(unit_masked))
            arith_eq_spans: list[tuple[int, int]] = []
            for eq_m in _INLINE_ARITH_CHAIN_RE.finditer(unit_for_nums):
                eq_txt = eq_m.group(0)
                if ("=" in eq_txt or "≈" in eq_txt) and any(op in eq_txt for op in ("+", "-", "−", "×", "·", "*", "÷", "/")):
                    arith_eq_spans.append((eq_m.start(), eq_m.end()))
            is_legislation_context = bool(
                re.search(r"\b(?:kanun\w*|mevzuat\w*|madde\w*|f[ıi]kra\w*|bent\w*|tebli[ğg]\w*|y[oö]netmelik\w*|genelge\w*|say[ıi]l[ıi])\b", folded_unit)
            )
            for nm in _UNIT_NUMBER_RE.finditer(unit_for_nums):
                raw_n = nm.group(1)
                canon_n = _canonical_num(raw_n)
                if not canon_n or canon_n in calc_nums:
                    continue
                full_m = nm.group(0).lower()
                has_unit = any(u in full_m for u in ("tl", "try", "usd", "eur", "₺", "$", "€", "%", "kg", "gun", "gün", "ay", "yil", "yıl", "adet"))
                try:
                    n_val = Decimal(canon_n)
                except InvalidOperation:
                    continue
                if not has_unit and "." not in canon_n and 0 <= n_val <= 20:
                    continue
                if not has_unit and "." not in canon_n and 1800 <= n_val <= 2100:
                    continue
                if all_web_entries and not has_unit and "." not in canon_n and 1000 <= n_val <= 2100:
                    continue

                owners = number_owners.get(canon_n, set())
                if not owners:
                    continue

                n_pos = nm.start()
                # Check if multiple entities appear before this number in an aggregate sentence
                preceding = [ek for pos, ek in ent_spans if pos <= n_pos]
                if is_aggregate_clause and len(set(preceding)) >= 2:
                    continue

                if not preceding:
                    # Sayıdan önce tanınan bir varlık yoksa sayının kime ait olduğu belirsizdir.
                    # Sonraki bir varlığa zorla bağlamak yanlış uyuşmazlık üretir.
                    continue
                paired_ek = preceding[-1]

                if canon_n in active_entities[paired_ek]:
                    continue
                if paired_ek in owners:
                    continue
                owner_docs = set().union(*(entity_docs.get(o, set()) for o in owners))
                paired_docs = entity_docs.get(paired_ek, set())
                # Açık dört işlem denkleminin operandı/sonucu olan sayıları aynı belgedeki farklı alan etiketleriyle uyuşmazlık sayma
                if (
                    any(eq_s <= nm.start(1) and nm.end(1) <= eq_e for eq_s, eq_e in arith_eq_spans)
                    and (paired_docs & owner_docs)
                ):
                    paired_is_field_or_doc = (
                        paired_ek in doc_level_keys
                        or bool(_FINANCIAL_FIELD_LABEL_RE.search(_fold_tr(entity_labels.get(paired_ek, paired_ek))))
                    )
                    all_owners_field_or_doc = all(
                        (o in doc_level_keys)
                        or bool(_FINANCIAL_FIELD_LABEL_RE.search(_fold_tr(entity_labels.get(o, o))))
                        for o in owners
                    )
                    if paired_is_field_or_doc and all_owners_field_or_doc:
                        continue
                # Birimsiz genel tam sayıları (ondalık/binlik ayraçlı tutar ve 11 haneli T.C. hariç)
                # farklı belge veya mevzuat referanslarıyla tutar uyuşmazlığı sayma
                if (
                    not has_unit
                    and "." not in raw_n
                    and "," not in raw_n
                    and len(canon_n) < 11
                    and (
                        not (paired_docs & owner_docs)
                        or paired_ek in doc_level_keys
                        or is_legislation_context
                    )
                ):
                    continue
                # Aynı belgedeki düzyazı satırı yalnızca üst belge adına yazılmışsa (rakip başka bir içerik varlığına değil) alt başlıkla çelişki sayılmaz
                if (
                    paired_ek in content_entity_keys
                    and paired_ek not in doc_level_keys
                    and not (owners & content_entity_keys)
                    and (paired_docs & owner_docs)
                ):
                    continue

                owner_names = ", ".join(sorted(entity_labels.get(o, o) for o in owners))
                paired_label = entity_labels.get(paired_ek, paired_ek)
                msg = (
                    f"Varlık-tutar uyuşmazlığı: '{paired_label}' ile eşleştirilen '{raw_n}' değeri "
                    f"kaynakta '{owner_names}' kaydına ait."
                )
                if msg not in seen_msgs:
                    seen_msgs.add(msg)
                    mismatches.append(msg)

    return mismatches


_POLARITY_PAIRS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "onay",
        re.compile(
            r"\bonaylanma\w*\b|\bonay\s+verilme\w*\b|\breddedil\w*\b|\bkabul\s+edilme\w*\b|\bonaysiz\w*\b"
        ),
        re.compile(
            r"\bonaylan(?:di|mistir|ir|acaktir|makta\w*)\b|\bonay\s+veril(?:di|mistir|ir|ecektir)\b|\bkabul\s+edil(?:di|mistir|ir)\b|\bonaylidir\b"
        ),
    ),
    (
        "izin",
        re.compile(r"\bizin(?:i|leri?)?\s+verilme\w*\b|\bizni\s+yoktur\b|\bizinli\s+degil\w*\b"),
        re.compile(r"\bizin(?:i|leri?)?\s+veril(?:ir|mektedir|mistir|di)\b|\bizinlidir\b"),
    ),
    (
        "uygunluk",
        re.compile(r"\buygun\s+degil\w*\b|\buygun\s+(?:gorul|bulun)ma\w*\b"),
        re.compile(r"\buygundur\b|\buygun\s+(?:gorul|bulun)(?:ur|mustur|du)\b"),
    ),
    (
        "yasak",
        re.compile(r"\byasak(?:tir|lanmistir|lanir)\b"),
        re.compile(r"\bserbesttir\b|\byasak\s+degildir\b"),
    ),
    (
        "odeme",
        re.compile(r"\bodenme(?:z|yecektir|mektedir|mistir)\b|\bodeme\s+yapilma\w*\b"),
        re.compile(r"\boden(?:ir|ecektir|mektedir|mistir)\b|\bodeme\s+yapil(?:ir|acaktir|mistir)\b"),
    ),
    (
        "fesih",
        re.compile(r"\bfeshedilemez\b|\bfeshi?\s+edilemez\b|\biptal\s+edilemez\b"),
        re.compile(r"\bfeshedilebilir\b|\bfeshi?\s+edilebilir\b|\biptal\s+edilebilir\b"),
    ),
    (
        "ceza_kesinti",
        re.compile(r"\b(?:ceza|kesinti)\s+(?:uygulanmaz|yapilmaz|kesilmez)\b"),
        re.compile(r"\b(?:ceza|kesinti)\s+(?:uygulanir|yapilir|kesilir)\b"),
    ),
    (
        "sorumluluk",
        re.compile(r"\b(?:sorumlu|yukumlu)\s+degildir\b"),
        re.compile(r"\b(?:sorumludur|yukumludur)\b"),
    ),
    (
        "gecerlilik",
        re.compile(r"\bgecerli\s+degildir\b|\bgecersizdir\b"),
        re.compile(r"\bgecerlidir\b"),
    ),
    (
        "zorunluluk",
        re.compile(r"\bzorunlu\s+degil\w*\b|\bgerekmez\b|\bgerekli\s+degil\w*\b|\btutulmaz\b|\byapilmaz\b"),
        re.compile(r"\bzorunlu(?:dur)?\b|\bgereklidir\b|\bgerekir\b|\btutul(?:ur|acaktir|malidir)\b"),
    ),
    (
        "surec_tamamlanma",
        re.compile(
            r"\b(?:beklenmesine|bekleniyor|beklenmektedir|cevap\s+yok\w*|cevap\s+gelme\w*|donus\w*\s+beklen\w*|"
            r"ertelendi\w*|ertelenmistir|birakildigi\s+goruldu|birakilmistir|"
            r"tamamlanmadi\w*|tamamlanmamis\w*|sonuclanmadi\w*|sonuclanmamis\w*)\b"
        ),
        re.compile(r"\b(?:tamamlandi\w*|tamamlanmistir|sonuclandi\w*|sonuclanmistir|bitirildi\w*)\b"),
    ),
)

_POLARITY_STOPWORDS = {
    "ve", "veya", "ile", "icin", "olan", "bir", "bu", "su", "o", "da", "de",
    "izin", "uygun", "uygundur", "degil", "degildir", "verilmemistir", "verilmistir",
    "verilir", "verilmez", "yasak", "yasaktir", "serbesttir", "gecerli", "gecerlidir",
    "gecersizdir", "sorumlu", "sorumludur", "yukumlu", "yukumludur", "odenir", "odenmez",
    "odeme", "yapilir", "yapilmaz", "kesinlikle", "hukum", "madde", "son", "belge", "gore",
    "not", "aciklama", "bilgi", "kural", "sozlesme", "onay", "onaylandi", "onaylanmadi",
    "onaylanmistir", "onaylanmamistir", "kabul", "reddedildi", "reddedilmistir",
    "zorunlu", "zorunludur", "gerekli", "gereklidir", "gerekmez", "tutulur", "tutulacaktır",
    "tamamlandi", "tamamlanmistir", "tamamlanmadi", "tamamlanmamistir",
    "sonuclandi", "sonuclanmistir", "sonuclanmadi", "beklenmesine", "bekleniyor",
    "ertelendi", "birakildigi", "goruldu",
}


def _topic_tokens(clause: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", clause) if t not in _POLARITY_STOPWORDS}


def detect_polarity_inversions(answer: str, source: str) -> list[str]:
    """Kaynaktaki olumsuz/yasaklayıcı veya olumlu koşulların yanıtta tersine çevrilmesini yakalar."""
    if not answer or not source:
        return []

    src_clauses = [
        _fold_tr(c.strip())
        for c in re.split(r"[\n\r.;!?]+", source)
        if c.strip()
    ]
    ans_clauses = [
        _fold_tr(c.strip())
        for c in re.split(r"[\n\r.;!?]+", answer)
        if c.strip()
    ]
    if not src_clauses or not ans_clauses:
        return []

    inversions: list[str] = []
    seen: set[str] = set()

    for fam_name, neg_re, pos_re in _POLARITY_PAIRS:
        src_neg_topics: list[tuple[str, set[str]]] = []
        src_pos_topics: list[tuple[str, set[str]]] = []
        for sc in src_clauses:
            has_neg = bool(neg_re.search(sc))
            has_pos = bool(pos_re.search(sc)) and not has_neg
            if has_neg:
                src_neg_topics.append((sc, _topic_tokens(sc)))
            if has_pos:
                src_pos_topics.append((sc, _topic_tokens(sc)))

        for ac in ans_clauses:
            # Skip meta-discussion/refusal phrasing
            if any(skip in ac for skip in ("yerine", "olmadigi", "bulunamadi", "kanit yok", "aksine")):
                continue
            ans_neg = neg_re.search(ac)
            ans_pos = pos_re.search(ac) and not ans_neg
            ac_topics = _topic_tokens(ac)

            if ans_pos and src_neg_topics:
                # Check if source actually supports the positive statement for overlapping topics
                supported_pos = any(
                    (not ac_topics or not pt or bool(ac_topics & pt))
                    for _, pt in src_pos_topics
                )
                matched_neg = (not src_pos_topics) or any(
                    (not ac_topics or not nt or bool(ac_topics & nt))
                    for _, nt in src_neg_topics
                )
                if matched_neg and not supported_pos:
                    msg = f"Koşul/kutupluluk tersine çevrildi ({fam_name}): kaynak olumsuz hüküm içerirken yanıt olumlu ifade kurdu."
                    if msg not in seen:
                        seen.add(msg)
                        inversions.append(msg)

            elif ans_neg and src_pos_topics:
                supported_neg = any(
                    (not ac_topics or not nt or bool(ac_topics & nt))
                    for _, nt in src_neg_topics
                )
                matched_pos = (not src_neg_topics) or any(
                    (not ac_topics or not pt or bool(ac_topics & pt))
                    for _, pt in src_pos_topics
                )
                if matched_pos and not supported_neg:
                    msg = f"Koşul/kutupluluk tersine çevrildi ({fam_name}): kaynak olumlu hüküm içerirken yanıt olumsuz ifade kurdu."
                    if msg not in seen:
                        seen.add(msg)
                        inversions.append(msg)

    return inversions


@dataclass
class ValidationReport:
    verified: bool
    numeric_verified: bool
    semantic_verified: bool
    unsupported_numbers: list[str] = field(default_factory=list)
    attribution_errors: list[str] = field(default_factory=list)
    polarity_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    arithmetic_errors: list[str] = field(default_factory=list)


def _split_evidence_name_tokens(person_name: str) -> list[str]:
    return [t for t in re.findall(r"[a-z]+", _fold_tr(person_name)) if len(t) >= 2]


def _text_mentions_person(person_name: str, text: str) -> bool:
    ptoks = _split_evidence_name_tokens(person_name)
    if len(ptoks) < 2:
        return False
    tf = _fold_tr(text)
    if re.search(r"\b" + r"\s+".join(re.escape(t) for t in ptoks) + r"\b", tf):
        return True
    words = re.findall(r"[a-z]+", tf)
    pos: list[int] = []
    used: set[int] = set()
    for t in ptoks:
        idx = next((i for i, w in enumerate(words) if w == t and i not in used), None)
        if idx is None:
            return False
        used.add(idx)
        pos.append(idx)
    return bool(pos) and (max(pos) - min(pos)) <= (len(ptoks) + 1)


def detect_person_profile_attribution_errors(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
) -> list[str]:
    """Kişi profili iddialarında kişi + rol + alan + konum eşleşmesini doğrular; sızıntı ve SGK/TCKN dönüşümünü yakalar."""
    if not answer or not answer.strip():
        return []
    errors: list[str] = []
    seen_errors: set[str] = set()

    def _add_err(msg: str) -> None:
        if msg not in seen_errors:
            seen_errors.add(msg)
            errors.append(msg)

    source_blob = "\n".join(
        f"{e.get('text') or e.get('content') or e.get('snippet') or ''} | {e.get('source_value') or ''}"
        for e in evidence_entries
    )
    source_fold = _fold_tr(source_blob)

    # 1. Doğrudan yanıt satırlarında !=11 haneli değerin veya SGK/Sicil numarasının TCKN olarak sunulması (red/uyarı satırları hariç)
    def _entry_text(e: dict[str, Any]) -> str:
        parts = [
            str(e.get("text") or e.get("content") or e.get("snippet") or ""),
            str(e.get("excerpt") or ""),
        ]
        if isinstance(e.get("cells"), list) and e["cells"]:
            cell_s = " | ".join(
                f"{c.get('column_header') or ''}: {c.get('cached_value') or c.get('raw_value') or ''}"
                for c in e["cells"]
                if str(c.get("cached_value") or c.get("raw_value") or "").strip()
            )
            if cell_s:
                parts.append(cell_s)
        return "\n".join(p for p in parts if p)

    for ln in answer.splitlines():
        s = ln.strip()
        if not s:
            continue
        s_fold = _fold_tr(s)
        if any(skip in s_fold for skip in ("dogrulama reddi", "tamamlama yapilmadi", "eksik veya gecersiz hane", "***", "esdegerlik olmadan")):
            continue
        m_tc = re.search(
            r"(?:t\.?\s*c\.?\s*kimlik(?:\s*numaras[ıi]\w*|\s*no\w*)?|tc\s*kimlik(?:\s*numaras[ıi]\w*|\s*no\w*)?|tckn\w*)\s*(?:[:\-]|\s+(?:ise|dir|dır|dur|dür|olan)?)\s*\*{0,2}\s*([0-9][0-9\s\-]{4,})",
            s,
            flags=re.IGNORECASE,
        )
        if m_tc:
            digits = re.sub(r"\D+", "", m_tc.group(1))
            if digits and (len(digits) != 11 or digits[0] == "0"):
                _add_err(
                    f"Geçersiz uzunlukta veya biçimde T.C. Kimlik Numarası ({digits}, {len(digits)} hane) doğrulamadan geçirilemez."
                )
            elif digits and evidence_entries:
                found_auth = False
                found_sgk_only = False
                for ent in evidence_entries:
                    et = _entry_text(ent)
                    if digits not in re.sub(r"[\s\-]+", "", et):
                        continue
                    for eln in et.splitlines():
                        if digits not in re.sub(r"[\s\-]+", "", eln):
                            continue
                        eln_f = _fold_tr(eln)
                        has_tc_lbl = any(k in eln_f for k in ("tckn", "kimlik no", "kimlik numara", "tc kimlik", "t.c"))
                        has_sgk_lbl = any(k in eln_f for k in ("sgk", "sosyal guvenlik", "sicil"))
                        if has_tc_lbl and not any(neg in eln_f for neg in ("degil", "farkli", "ayri")):
                            found_auth = True
                        elif has_sgk_lbl and not has_tc_lbl:
                            found_sgk_only = True
                if found_sgk_only and not found_auth:
                    _add_err(
                        f"'{digits}' değeri kaynakta yalnızca SGK/Sicil alanı olarak geçiyor; "
                        "açık eşdeğerlik olmadan T.C. Kimlik No olarak atanamaz."
                    )

    _SECONDARY_ROLE_KW = (
        "amir", "yonetici", "mudur", "ekip basi", "sef", "ustabasi", "kefil",
        "veli", "vasi", "ebeveyn", "tanik", "sahit", "imza", "onaylayan",
        "egitmen", "egitici", "egitimi veren", "isveren", "refakatci",
    )

    # 2. Kişi başlıkları (### 1. Ad Soyad / ### Ad Soyad) bazında alan + kişi + konum doğrulaması
    heading_matches = list(re.finditer(r"(?m)^#{2,4}\s*(?:\d+\.\s*)?([^\n]+)$", answer))
    for idx_h, hm in enumerate(heading_matches):
        h_raw = hm.group(1).strip()
        h_name = _fold_tr(h_raw)
        name_tokens = [t for t in re.findall(r"[a-z]+", h_name) if len(t) >= 2]
        sec_start = hm.end()
        sec_end = heading_matches[idx_h + 1].start() if idx_h + 1 < len(heading_matches) else len(answer)
        sec_body = answer[sec_start:sec_end]

        if len(name_tokens) >= 3:
            middle_toks = set(name_tokens[1:-1])
            m_baba = re.search(r"baba\s*ad[ıi]\s*[:\-]\s*\*{0,2}\s*([^\n—|]+)", sec_body, flags=re.IGNORECASE)
            if m_baba:
                baba_fold = _fold_tr(m_baba.group(1))
                baba_words = set(re.findall(r"[a-z]+", baba_fold))
                if baba_words & middle_toks:
                    has_explicit_baba_in_src = bool(
                        re.search(
                            rf"baba\s*ad[i]?\s*[:\-]\s*{re.escape(baba_fold)}",
                            source_fold,
                        )
                    )
                    if not has_explicit_baba_in_src:
                        _add_err(
                            f"'{h_raw}' için orta ad açık Baba Adı kanıtı olmadan baba adı olarak atanamaz."
                        )

        # Kişi bölümündeki alan satırlarını denetle
        for bln in sec_body.splitlines():
            bs = bln.strip()
            if not bs:
                continue
            bs_clean = re.sub(r"^[-*•]\s*", "", bs)
            bs_fold = _fold_tr(bs_clean)
            if any(
                bs_fold.startswith(skip)
                for skip in (
                    "durum:", "dogrulama reddi:", "butce notu:", "aidiyet uyarisi:",
                    "bilgi:", "hata:", "kapsam:", "arastirma izi:", "verilen ipucu",
                )
            ):
                continue
            m_kv = re.match(r"^\*{0,2}([^:*]+?)\*{0,2}\s*:\s*\*{0,2}(.+)$", bs_clean)
            if not m_kv:
                continue
            flabel = m_kv.group(1).strip()
            fval_full = m_kv.group(2).strip()
            flabel_f = _fold_tr(flabel)
            claim_segments = [sg.strip() for sg in re.split(r"\s*\|\s*", fval_full) if sg.strip()]
            for seg_full in claim_segments:
                # Kaynak markdown bağlantısını ayırıp asıl değeri al
                fval_core = re.split(r"\s+—\s+|\[[^]]+]\(#source:", seg_full, maxsplit=1)[0].strip()
                scope_info = _parse_claim_scope_from_text(seg_full, is_bordro=flabel_f.startswith("bordro"))
                fval_core = re.sub(r"\([^)]*\)$", "", fval_core).strip() if flabel_f.startswith("bordro") else fval_core
                seg_fold = _fold_tr(seg_full)
                core_fold = _fold_tr(fval_core)
                if (
                    not fval_core
                    or "belirsiz" in seg_fold
                    or "kullanici beyani" in seg_fold
                    or (
                        (
                            _sentence_indicates_missing_info(core_fold)
                            or any(
                                mp in core_fold
                                for mp in (
                                    "bulunamadi",
                                    "yer almiyor",
                                    "yer almamaktadir",
                                    "tespit edilemedi",
                                    "bilinmiyor",
                                    "mevcut degil",
                                    "kaydi yok",
                                    "yoktur",
                                )
                            )
                        )
                        and not re.search(r"\d{4,}", fval_core)
                    )
                ):
                    continue

                rel_entries, scope_mismatch_reason = _filter_entries_by_claim_scope(
                    evidence_entries,
                    scope_info,
                    person_name=h_raw,
                    strict_bordro=flabel_f.startswith("bordro"),
                )
                if scope_mismatch_reason:
                    _add_err(f"'{h_raw}' profiline yazılan '{flabel}: {fval_core}' {scope_mismatch_reason}")
                    continue

                # A. TCKN satırı: SGK'dan eşdeğerliksiz çevrim + harici belge dışı uydurma kontrolü
                if "kimlik" in flabel_f or flabel_f == "tckn":
                    tc_digits = re.sub(r"\D+", "", fval_core)
                    if len(tc_digits) != 11 or tc_digits.startswith("0"):
                        _add_err(f"'{h_raw}' için T.C. Kimlik No ({tc_digits}) geçerli 11 hane değil.")
                        continue
                    if rel_entries:
                        found_authorized = False
                        found_only_sgk = False
                        for ent in rel_entries:
                            et = _entry_text(ent)
                            if tc_digits not in re.sub(r"[\s\-]+", "", et):
                                continue
                            for eln in et.splitlines():
                                eln_compact = re.sub(r"[\s\-]+", "", eln)
                                if tc_digits not in eln_compact:
                                    continue
                                eln_f = _fold_tr(eln)
                                has_tc_lbl = any(k in eln_f for k in ("tckn", "kimlik no", "kimlik numara", "tc kimlik", "t.c"))
                                has_sgk_lbl = any(k in eln_f for k in ("sgk", "sosyal guvenlik", "sicil"))
                                if has_tc_lbl and not any(neg in eln_f for neg in ("degil", "farkli", "ayri")):
                                    found_authorized = True
                                elif has_sgk_lbl and not has_tc_lbl:
                                    found_only_sgk = True
                                elif _text_mentions_person(h_raw, eln):
                                    found_authorized = True
                        if found_only_sgk and not found_authorized:
                            _add_err(
                                f"'{h_raw}' için '{tc_digits}' değeri kaynakta yalnızca SGK/Sicil alanı olarak geçiyor; "
                                "açık eşdeğerlik olmadan T.C. Kimlik No olarak atanamaz."
                            )

                # B. Değerin kanıt içinde yalnızca başka kişi veya ikincil rol (Amir/Kefil vb.) altında geçip geçmediğini denetle
                val_fold = _fold_tr(fval_core)
                val_key = re.sub(r"\s+", " ", val_fold).strip()
                val_cmp = re.sub(r"\s*(?:tl|try|usd|eur)\b|[₺$€]", "", val_key).strip() if flabel_f.startswith("bordro") else val_key
                is_bordro_field = flabel_f.startswith("bordro")
                claimed_amts = _extract_signed_amount_parts(fval_core) if is_bordro_field else []
                claimed_main = claimed_amts[0] if claimed_amts else None
                claimed_curr_norm = ""
                if is_bordro_field:
                    if claimed_main and claimed_main[2]:
                        claimed_curr_norm = claimed_main[2]
                    elif re.search(r"\b(?:tl|try)\b|₺", val_key):
                        claimed_curr_norm = "TL"
                    elif re.search(r"\beuro?\b|€", val_key):
                        claimed_curr_norm = "EUR"
                    elif re.search(r"\b(?:usd|dolar)\b|\$", val_key):
                        claimed_curr_norm = "USD"
                nums_v = re.findall(r"\d{3,}", re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", val_cmp))
                if len(val_key) >= 3 and rel_entries:
                    any_matching_support = False
                    any_foreign_only = False
                    sign_conflict = False
                    curr_conflict = False
                    for ent in rel_entries:
                        et = _entry_text(ent)
                        et_f = _fold_tr(et)
                        et_compact_nums = re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", et_f)
                        if val_cmp not in et_f and not (nums_v and all(n in et_compact_nums for n in nums_v)) and not (
                            claimed_main and any(a[1] == claimed_main[1] for a in _extract_signed_amount_parts(et))
                        ):
                            continue
                        # Bu kanıt parçası hedef kişiye mi yoksa başka role/kişiye mi ait?
                        for eln in et.splitlines():
                            eln_f = _fold_tr(eln)
                            eln_compact_nums = re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", eln_f)
                            if val_cmp not in eln_f and not (nums_v and all(n in eln_compact_nums for n in nums_v)) and not (
                                claimed_main and any(a[1] == claimed_main[1] for a in _extract_signed_amount_parts(eln))
                            ):
                                continue
                            if "|" in eln and ":" in eln:
                                # 'Personel: Deniz Kaya | Amir: Can Demir | Amir Doğum Yeri: TESTKENT' biçimli satır
                                segs = [sg.strip() for sg in eln.split("|") if ":" in sg]
                                held_sec_roles: set[str] = set()
                                holds_subject = False
                                for psg in segs:
                                    pk, pv = psg.split(":", 1)
                                    pk_f = _fold_tr(pk)
                                    if _text_mentions_person(h_raw, pv):
                                        matched_sec = [rk for rk in _SECONDARY_ROLE_KW if rk in pk_f]
                                        if matched_sec:
                                            held_sec_roles.update(matched_sec)
                                        else:
                                            holds_subject = True
                                role_curr_conflict = False
                                if claimed_curr_norm:
                                    for csg in segs:
                                        ck, cv = csg.split(":", 1)
                                        ck_f, cv_f = _fold_tr(ck), _fold_tr(cv)
                                        if not re.search(r"\b(?:para\s*birim\w*|doviz\w*|kur\s*birim\w*|birim|currency)\b", ck_f):
                                            continue
                                        seg_curr = ""
                                        if re.search(r"\b(?:tl|try)\b|₺", cv_f):
                                            seg_curr = "TL"
                                        elif re.search(r"\beuro?\b|€", cv_f):
                                            seg_curr = "EUR"
                                        elif re.search(r"\b(?:usd|dolar)\b|\$", cv_f):
                                            seg_curr = "USD"
                                        if not seg_curr:
                                            continue
                                        seg_sec = [rk for rk in _SECONDARY_ROLE_KW if rk in ck_f]
                                        if seg_sec:
                                            if any(rk in held_sec_roles for rk in seg_sec) and seg_curr != claimed_curr_norm:
                                                role_curr_conflict = True
                                        elif holds_subject and not held_sec_roles and seg_curr != claimed_curr_norm:
                                            role_curr_conflict = True
                                for sg in segs:
                                    sk, sv = sg.split(":", 1)
                                    sk_f, sv_f = _fold_tr(sk), _fold_tr(sv)
                                    sv_compact_nums = re.sub(r"(?<=\d)[.,](?=\d{3}\b)", "", sv_f)
                                    seg_matched = False
                                    if is_bordro_field and claimed_main is not None:
                                        sv_amts = _extract_signed_amount_parts(sv)
                                        canon_hits = [a for a in sv_amts if a[1] == claimed_main[1]]
                                        if not canon_hits:
                                            continue
                                        same_sign_hits = [a for a in canon_hits if a[0] == claimed_main[0]]
                                        if not same_sign_hits:
                                            sign_conflict = True
                                            continue
                                        lbl_curr = _canon_currency_code(sk)
                                        if not lbl_curr:
                                            if re.search(r"\beuro?\b", sk_f) or "€" in sk:
                                                lbl_curr = "EUR"
                                            elif re.search(r"\b(?:usd|dolar)\b", sk_f) or "$" in sk:
                                                lbl_curr = "USD"
                                            elif re.search(r"\b(?:tl|try)\b", sk_f) or "₺" in sk:
                                                lbl_curr = "TL"
                                        explicit_currs = [a[2] for a in same_sign_hits if a[2]]
                                        if claimed_curr_norm:
                                            if (explicit_currs and claimed_curr_norm not in explicit_currs) or (
                                                lbl_curr and lbl_curr != claimed_curr_norm
                                            ):
                                                curr_conflict = True
                                                continue
                                        seg_matched = True
                                    elif val_cmp in sv_f or (nums_v and all(n in sv_compact_nums for n in nums_v)):
                                        seg_matched = True

                                    if seg_matched:
                                        if any(rk in sk_f for rk in _SECONDARY_ROLE_KW):
                                            # Bu sütun ikincil role ait! Hedef kişi o rolde değilse sızıntıdır.
                                            role_word = next(rk for rk in _SECONDARY_ROLE_KW if rk in sk_f)
                                            person_holds_role = role_word in held_sec_roles
                                            if person_holds_role and not role_curr_conflict:
                                                any_matching_support = True
                                            elif person_holds_role and role_curr_conflict:
                                                curr_conflict = True
                                            else:
                                                any_foreign_only = True
                                        elif _text_mentions_person(h_raw, eln):
                                            if role_curr_conflict:
                                                curr_conflict = True
                                            else:
                                                any_matching_support = True
                            else:
                                # Tek blok/satır: etikette ikincil rol veya başka kişi adı var mı?
                                if is_bordro_field and claimed_main is not None:
                                    eln_amts = _extract_signed_amount_parts(eln)
                                    canon_hits = [a for a in eln_amts if a[1] == claimed_main[1]]
                                    if not canon_hits:
                                        continue
                                    same_sign_hits = [a for a in canon_hits if a[0] == claimed_main[0]]
                                    if not same_sign_hits:
                                        sign_conflict = True
                                        continue
                                    explicit_currs = [a[2] for a in same_sign_hits if a[2]]
                                    if claimed_curr_norm and explicit_currs and claimed_curr_norm not in explicit_currs:
                                        curr_conflict = True
                                        continue
                                lbl_seg = eln_f.split(":", 1)[0] if ":" in eln_f else ""
                                if lbl_seg and any(rk in lbl_seg for rk in _SECONDARY_ROLE_KW):
                                    role_word = next(rk for rk in _SECONDARY_ROLE_KW if rk in lbl_seg)
                                    person_holds_role_block = any(
                                        (
                                            ":" in pl
                                            and role_word in _fold_tr(pl.split(":", 1)[0])
                                            and not any(
                                                ak in _fold_tr(pl.split(":", 1)[0])
                                                for ak in ("dogum", "ucret", "maas", "tutar", "tc", "kimlik", "sgk", "sicil", "tarih", "gorev", "unvan", "santiye", "proje", "baba", "anne")
                                            )
                                            and _text_mentions_person(h_raw, pl.split(":", 1)[1])
                                        )
                                        for pl in et.splitlines()
                                    )
                                    if person_holds_role_block:
                                        any_matching_support = True
                                    else:
                                        any_foreign_only = True
                                elif _text_mentions_person(h_raw, et):
                                    any_matching_support = True
                    if sign_conflict and not any_matching_support:
                        _add_err(
                            f"'{h_raw}' profiline yazılan '{flabel}: {fval_core}' tutarının işareti kaynak kanıtıyla çelişiyor (eksi işareti korunmamış)."
                        )
                    elif curr_conflict and not any_matching_support:
                        _add_err(
                            f"'{h_raw}' profiline yazılan '{flabel}: {fval_core}' tutarının para birimi kaynak kanıtıyla çelişiyor."
                        )
                    elif any_foreign_only and not any_matching_support:
                        _add_err(
                            f"'{h_raw}' profiline yazılan '{flabel}: {fval_core}' kaynakta başka bir role/kişiye ait."
                        )
                    elif not any_matching_support and any(_text_mentions_person(h_raw, _entry_text(e)) for e in rel_entries):
                        if any(k in flabel_f for k in ("kimlik", "sgk", "dogum", "baba", "anne", "bordro", "ucret", "maas", "egitim", "giris", "ayrilis")):
                            _add_err(
                                f"'{h_raw}' profiline yazılan '{flabel}: {fval_core}' bu kişiye ait kaynak kanıtında bulunamadı."
                            )

    return errors


_SAFE_ABBREV_SENT_SPLIT_RE = re.compile(
    r"(?<!\bT\.C\.)(?<!\bNo\.)(?<!\bDr\.)(?<!\bAv\.)(?<!\bvb\.)(?<!\bvs\.)(?<!\bProf\.)(?<=[.!?])\s+|;",
    flags=re.IGNORECASE,
)

_ROW_META_LABELS = {
    "ad soyad", "adi soyadi", "personel", "kisi", "durum", "belge turu", "belge",
    "sayfa", "dosya", "satir", "kapsam", "arastirma izi", "kaynak", "dayanak",
}

_ROW_GENERIC_TEXT_VALUES = {
    "kaynakla dogrulandi", "incelenen kaynaklarda bulunamadi", "kullanici beyani",
    "belirsiz", "bilinmiyor", "mevcut degil", "bulunamadi", "yoktur",
    "personel ozluk kaydi", "ozluk kaydi", "personel kaydi", "tc kimlik no",
    "turkiye cumhuriyeti", "europe/istanbul", "utc",
}


_PERSON_FIELD_LABELS: dict[str, str] = {
    "tc_kimlik_no": "T.C. Kimlik No",
    "sgk_sicil_no": "SGK Sicil No",
    "gorev_unvan": "Görev / Ünvan",
    "santiye_proje": "Şantiye / Proje",
    "dogum_tarihi": "Doğum Tarihi",
    "dogum_yeri": "Doğum Yeri",
    "baba_adi": "Baba Adı",
    "anne_adi": "Anne Adı",
    "egitim_tarihi": "Eğitim Tarihi",
    "ise_giris_tarihi": "İşe Giriş Tarihi",
    "isten_ayrilis_tarihi": "İşten Ayrılış Tarihi",
    "calisma_durumu": "Çalışma Durumu",
    "bordro_ucret": "Bordro / Ücret",
}

_PERSON_SECONDARY_ROLE_KEY_WORDS = (
    "amir", "yonetici", "mudur", "ekip basi", "sef", "ustabasi", "kefil",
    "veli", "vasi", "ebeveyn", "tanik", "sahit", "imza", "onaylayan",
    "egitmen", "egitici", "isveren", "refakatci",
)


def _canon_person_field_key(raw_label: str) -> str:
    """Tablo başlığı veya anahtar etiketini kanonik kişi alan anahtarına eşler."""
    norm = _fold_tr(str(raw_label or "")).strip(" *-_.:()[]")
    if not norm or norm in _ROW_META_LABELS or norm in {
        "alan", "bilgi", "deger", "ozellik", "veri", "sira", "no", "kayit",
    }:
        return ""
    norm = re.sub(r"['’](?:n[ıiuü]n|[ıiuü]n|s[ıiuü]|[ıiuü]|lar[ıi]?)$", "", norm).strip()
    if any(k in norm for k in ("tc kimlik", "t.c", "tckn", "tckno", "kimlik no", "kimlik numara")):
        return "tc_kimlik_no"
    if any(k in norm for k in ("sgk", "sosyal guvenlik", "sigorta sicil")) or norm in ("sicil", "sicil no", "sicil numarasi"):
        return "sgk_sicil_no"
    if re.search(r"\b(?:dogum\s*tarih\w*|d\.?\s*tarih\w*)\b", norm):
        return "dogum_tarihi"
    if re.search(r"\b(?:dogum\s*yer\w*|d\.?\s*yer\w*|memleket)\b", norm):
        return "dogum_yeri"
    if re.search(r"\bbaba\s*ad[ıi]?\b", norm):
        return "baba_adi"
    if re.search(r"\b(?:anne|ana)\s*ad[ıi]?\b", norm):
        return "anne_adi"
    if re.search(r"\b(?:egitim|sertifika|katilim|isg)\s*tarih\w*\b", norm):
        return "egitim_tarihi"
    if re.search(r"\b(?:ise\s*giris|giris\s*bildirge\w*|ise\s*baslama)\s*tarih\w*\b", norm) or norm == "giris tarihi":
        return "ise_giris_tarihi"
    if re.search(r"\b(?:isten\s*ayrilis|isten\s*cikis|ayrilis|cikis)\s*tarih\w*\b", norm):
        return "isten_ayrilis_tarihi"
    if re.search(r"\bcalisma\s*durum\w*\b", norm):
        return "calisma_durumu"
    if (
        re.search(r"\b(?:gorev\w*|unvan\w*|mesle[gk]\w*|pozisyon\w*|brans\w*)\b", norm)
        and "tarih" not in norm
        and not any(rk in norm for rk in _PERSON_SECONDARY_ROLE_KEY_WORDS)
    ):
        return "gorev_unvan"
    if (
        re.search(r"\b(?:santiye\w*|proje\w*|isyeri|calisma\s*yeri|birim\w*|bolum\w*)\b", norm)
        and "tarih" not in norm
        and not any(rk in norm for rk in ("para birim", "doviz", "kur birim"))
    ):
        return "santiye_proje"
    if (
        re.search(r"\b(?:net\s*ucret|brut\s*ucret|net\s*maas|brut\s*maas|odenecek\s*tutar|toplam\s*kazanc|ucret|maas|bordro)\b", norm)
        and "hesap" not in norm
        and not any(rk in norm for rk in ("para birim", "doviz", "donem"))
    ):
        return "bordro_ucret"
    return ""


def detect_person_row_attribution_errors(
    answer: str,
    *,
    person_records: Optional[Sequence[Any]] = None,
    evidence_entries: Sequence[dict[str, Any]] = (),
) -> list[str]:
    """Nihai yanıtta geçen her kişi–alan–değer eşleşmesini doğrulanmış kişi satırları ve kanıtlarla karşılaştırır."""
    if not answer or not answer.strip():
        return []
    if not person_records and not evidence_entries:
        return []

    def _norm_pname(name: str) -> str:
        toks = [t for t in re.findall(r"[a-z]+", _fold_tr(name)) if len(t) >= 2]
        return " ".join(toks).strip()

    people: dict[str, dict[str, Any]] = {}

    def _reg_person(raw_name: str, status: str = "") -> Optional[str]:
        nm = str(raw_name or "").strip()
        pk = _norm_pname(nm)
        toks = pk.split()
        if len(toks) < 2:
            return None
        info = people.get(pk)
        if info is None:
            info = {
                "label": nm,
                "tokens": toks,
                "status": "unknown",
                "tckns": set(),
                "numbers": set(),
                "text_values": {},
                "field_entries": {},
            }
            people[pk] = info
        st_f = _fold_tr(status)
        if st_f:
            if any(k in st_f for k in ("bulunamadi", "okunamadi", "kontrol edilmedi", "not_found", "unreadable", "unchecked")):
                if info["status"] == "unknown":
                    info["status"] = "missing"
            elif any(k in st_f for k in ("dogrulandi", "kullanici beyani", "kismi", "verified", "partial", "conflict")):
                info["status"] = "found"
        return pk

    def _phrase_in_folded(phrase_fold: str, text_fold: str) -> bool:
        if not phrase_fold or not text_fold:
            return False
        left_b = r"(?<![a-z0-9-])" if phrase_fold[0].isalnum() else r"(?:(?<=^)|(?<=[\s|,:;(\[-]))"
        right_b = r"(?:['’][a-z]+|(?:dir|dur|tir|tur|ydi|ydu|mis|mus))?(?![a-z0-9])"
        return bool(re.search(left_b + re.escape(phrase_fold) + right_b, text_fold))

    def _iter_scoped_kv_pairs(person_label: str, txt: str) -> list[tuple[str, str]]:
        out_pairs: list[tuple[str, str]] = []
        raw_lines = str(txt or "").splitlines()
        block_held_sec: set[str] = set()
        for bln in raw_lines:
            if "|" in bln or ":" not in bln:
                continue
            bk_raw, bv_raw = bln.split(":", 1)
            bk_f = _fold_tr(bk_raw).strip(" *-_")
            b_attr = any(
                ak in bk_f
                for ak in (
                    "dogum", "ucret", "maas", "tutar", "tc", "kimlik", "sgk", "sicil",
                    "tarih", "gorev", "unvan", "santiye", "proje", "baba", "anne",
                    "para", "birim", "donem", "calisma",
                )
            )
            if not b_attr and _text_mentions_person(person_label, bv_raw):
                for rk in _PERSON_SECONDARY_ROLE_KEY_WORDS:
                    if rk in bk_f:
                        block_held_sec.add(rk)

        for ln in raw_lines:
            segs = [sg.strip() for sg in ln.split("|")] if "|" in ln else [ln.strip()]
            kv_segs: list[tuple[str, str, str]] = []
            for sg in segs:
                if ":" not in sg:
                    continue
                k_raw, v_raw = sg.split(":", 1)
                k_f = _fold_tr(k_raw).strip(" *-_")
                if not k_f or k_f in _ROW_META_LABELS:
                    continue
                kv_segs.append((k_raw, k_f, v_raw))

            held_sec_roles: set[str] = set(block_held_sec)
            holds_primary = False
            foreign_primary = False
            if "|" in ln:
                for _kr, kf, vr in kv_segs:
                    is_attr_col = any(
                        ak in kf
                        for ak in (
                            "dogum", "ucret", "maas", "tutar", "tc", "kimlik", "sgk", "sicil",
                            "tarih", "gorev", "unvan", "santiye", "proje", "baba", "anne",
                            "para", "birim", "donem", "calisma",
                        )
                    )
                    if is_attr_col or len(_norm_pname(vr).split()) < 2:
                        continue
                    sec_hits = [rk for rk in _PERSON_SECONDARY_ROLE_KEY_WORDS if rk in kf]
                    if _text_mentions_person(person_label, vr):
                        if sec_hits:
                            held_sec_roles.update(sec_hits)
                        else:
                            holds_primary = True
                    else:
                        if not sec_hits:
                            foreign_primary = True

            for k_raw, k_f, v_raw in kv_segs:
                sec_in_key = [rk for rk in _PERSON_SECONDARY_ROLE_KEY_WORDS if rk in k_f]
                if sec_in_key:
                    if not any(rk in held_sec_roles for rk in sec_in_key):
                        continue
                elif "|" in ln and foreign_primary and not holds_primary:
                    continue
                out_pairs.append((k_raw, v_raw))
        return out_pairs

    def _add_val(pk: str, val_raw: Any, *, field_key: str = "", is_tckn: bool = False) -> None:
        v_str = str(val_raw or "").strip()
        if not v_str:
            return
        v_fold = _fold_tr(v_str)
        v_clean_cmp = re.sub(r"\s+", " ", v_fold).strip(" .,:;-|")
        if (
            "kullanici beyani" in v_fold
            or v_clean_cmp in _EMPTY_CELL_PLACEHOLDERS
            or v_clean_cmp in {"belirsiz", "bilinmiyor", "mevcut degil", "bulunamadi", "yoktur"}
        ):
            return
        info = people[pk]
        if info["status"] == "unknown":
            info["status"] = "found"
        canon_fk = "tc_kimlik_no" if is_tckn else (_canon_person_field_key(field_key) or (
            str(field_key).strip() if str(field_key).strip() in _PERSON_FIELD_LABELS else ""
        ))
        f_bucket = None
        if canon_fk:
            f_bucket = info["field_entries"].setdefault(
                canon_fk, {"tckns": set(), "numbers": set(), "text_values": {}, "raw_values": []}
            )
            if v_str not in f_bucket["raw_values"]:
                f_bucket["raw_values"].append(v_str)
        for tc in re.findall(r"(?<!\d)\d{11}(?!\d)", re.sub(r"[\s\-]+", "", v_str)):
            if is_tckn or field_key == "tc_kimlik_no" or canon_fk == "tc_kimlik_no" or not tc.startswith("0"):
                info["tckns"].add(tc)
                info["numbers"].add(tc)
                if f_bucket is not None:
                    f_bucket["tckns"].add(tc)
                    f_bucket["numbers"].add(tc)
        v_no_dates = _strip_written_dates(v_str)
        for cn in _extract_significant_numbers(v_no_dates):
            info["numbers"].add(cn)
            if f_bucket is not None:
                f_bucket["numbers"].add(cn)
        for big_d in re.findall(r"(?<!\d)\d{5,}(?!\d)", v_no_dates):
            info["numbers"].add(big_d)
            if f_bucket is not None:
                f_bucket["numbers"].add(big_d)

        # Metinsel alan değeri (ör. Görev, Ünvan, Doğum Yeri, Proje, Şantiye)
        v_clean_txt = re.sub(r"\s+", " ", v_fold).strip(" .,:;-|")
        if (
            canon_fk != "tc_kimlik_no"
            and field_key != "tc_kimlik_no"
            and len(v_clean_txt) >= 4
            and re.search(r"[a-z]{3,}", v_clean_txt)
            and v_clean_txt not in _ROW_GENERIC_TEXT_VALUES
            and v_clean_txt != pk
            and not all(tok in info["tokens"] for tok in re.findall(r"[a-z]+", v_clean_txt))
        ):
            info["text_values"].setdefault(v_clean_txt, v_str)
            if f_bucket is not None:
                f_bucket["text_values"].setdefault(v_clean_txt, v_str)

    def _scan_kv_text(pk: str, txt: str) -> None:
        p_lbl = people[pk]["label"]
        for k_raw, v_raw in _iter_scoped_kv_pairs(p_lbl, txt):
            k_f = _fold_tr(k_raw).strip(" *-_")
            canon_k = _canon_person_field_key(k_f)
            is_tc_lbl = (canon_k == "tc_kimlik_no") or any(
                tk in k_f for tk in ("tc kimlik", "t.c", "tckn", "kimlik no", "kimlik numara")
            )
            fkey_guess = "tc_kimlik_no" if is_tc_lbl else (canon_k or k_f)
            _add_val(pk, v_raw, field_key=fkey_guess, is_tckn=is_tc_lbl)

    for rec in (person_records or ()):
        if not isinstance(rec, dict):
            continue
        r_stat = str(rec.get("status") or "")
        pk = _reg_person(str(rec.get("person_name") or ""), status=r_stat)
        if not pk:
            continue
        if people[pk]["status"] == "found" and rec.get("field_value"):
            req_f = str(rec.get("requested_field") or "")
            fv = str(rec.get("field_value") or "").strip()
            is_tc_fv = req_f == "tc_kimlik_no" or bool(re.fullmatch(r"\d{11}", re.sub(r"\D+", "", fv)))
            _add_val(pk, fv, field_key=req_f or ("tc_kimlik_no" if is_tc_fv else ""), is_tckn=is_tc_fv)
        claims_map = rec.get("claims") or (rec.get("read_scope") or {}).get("claims") or {}
        if isinstance(claims_map, dict):
            for fkey, clist in claims_map.items():
                for c_item in (clist or []):
                    if not isinstance(c_item, dict):
                        continue
                    _add_val(
                        pk,
                        c_item.get("value"),
                        field_key=str(fkey),
                        is_tckn=(str(fkey) == "tc_kimlik_no"),
                    )
                    ctx_ex = str(c_item.get("context_excerpt") or c_item.get("excerpt") or "").strip()
                    if ctx_ex:
                        _scan_kv_text(pk, ctx_ex)
        if people[pk]["status"] == "found":
            for cand in (rec.get("candidates") or []):
                if not isinstance(cand, dict):
                    continue
                if str(cand.get("value") or "").strip() == str(rec.get("field_value") or "").strip():
                    c_ex = str(cand.get("excerpt") or "").strip()
                    if c_ex:
                        _scan_kv_text(pk, c_ex)

    for ent in evidence_entries:
        if not isinstance(ent, dict) or ent.get("is_delegated_summary"):
            continue
        if str(ent.get("source_type") or "") == "clock":
            continue
        ev_txt = "\n".join(
            str(x)
            for x in (ent.get("text") or ent.get("content") or ent.get("snippet") or "", ent.get("excerpt") or "")
            if x
        )
        p_nm = str(ent.get("person_name") or ent.get("entity") or "").strip()
        if not p_nm and ev_txt:
            lbl_names: list[str] = []
            for m_nm in re.finditer(
                r"(?im)^(?:ad\s*soyad|ad[ıi]\s*soyad[ıi]|personel(?:\s+ad[ıi]\s*soyad[ıi])?|[çc]al[ıi][şs]an|kat[ıi]l[ıi]mc[ıi])\s*:\s*([^\n|]{3,60})$",
                ev_txt,
            ):
                cand_nm = m_nm.group(1).strip(" .,:;-")
                if cand_nm and len(_norm_pname(cand_nm).split()) >= 2:
                    lbl_names.append(cand_nm)
            uniq_lbl_pks = {_norm_pname(x) for x in lbl_names if _norm_pname(x)}
            if len(uniq_lbl_pks) == 1 and lbl_names:
                p_nm = lbl_names[0]
        if not p_nm:
            continue
        pk = _reg_person(p_nm, status="found")
        if not pk:
            continue
        _scan_kv_text(pk, ev_txt)

    if not people:
        return []
    if len(people) < 2 and not any(inf["tckns"] for inf in people.values()):
        return []

    tckn_owners: dict[str, set[str]] = {}
    number_owners: dict[str, set[str]] = {}
    text_val_owners: dict[str, tuple[str, set[str]]] = {}
    all_name_toks = {tok for inf in people.values() for tok in inf["tokens"]}

    for pk, inf in people.items():
        for tc in inf["tckns"]:
            tckn_owners.setdefault(tc, set()).add(pk)
        for num in inf["numbers"]:
            number_owners.setdefault(num, set()).add(pk)
        for nv, raw_disp in inf["text_values"].items():
            nv_toks = set(re.findall(r"[a-z]+", nv))
            if nv_toks and nv_toks <= all_name_toks:
                continue
            if nv not in text_val_owners:
                text_val_owners[nv] = (raw_disp, set())
            text_val_owners[nv][1].add(pk)

    person_patterns: list[tuple[str, re.Pattern[str]]] = []
    for pk, inf in sorted(people.items(), key=lambda kv: -len(kv[1]["tokens"])):
        pat_s = r"\b" + r"\s+".join(re.escape(t) for t in inf["tokens"]) + r"(?:['’]?[a-z]+)?\b"
        person_patterns.append((pk, re.compile(pat_s)))

    def _find_persons(folded_txt: str) -> list[tuple[int, int, str]]:
        spans: list[tuple[int, int, str]] = []
        used_ranges: list[tuple[int, int]] = []
        for pk, pat in person_patterns:
            for m in pat.finditer(folded_txt):
                st, en = m.start(), m.end()
                if any(not (en <= us or st >= ue) for us, ue in used_ranges):
                    continue
                used_ranges.append((st, en))
                spans.append((st, en, pk))
        spans.sort(key=lambda x: x[0])
        return spans

    def _fmt_owners(owner_pks: set[str]) -> str:
        return ", ".join(sorted(people[o]["label"] for o in owner_pks if o in people))

    clean_ans = re.sub(r"\s*—\s*\[[^]]+]\(#source:[^)]+\)(?:\s*·\s*[^\n|]+)?", "", answer)
    clean_ans = re.sub(r"\[([^]]+)]\(#source:[^)]+\)", "", clean_ans)
    clean_ans = re.sub(r"\[\s*\d+(?:\s*[-,–]\s*\d+)*\s*]", "", clean_ans)
    clean_ans = clean_ans.replace("**", "").replace("__", "")

    errors: list[str] = []
    seen_errors: set[str] = set()

    def _add_err(msg: str) -> None:
        if msg not in seen_errors:
            seen_errors.add(msg)
            errors.append(msg)

    def _check_segment(pk: str, seg_txt: str, *, field_label: str = "") -> None:
        seg_clean = (seg_txt or "").strip()
        if not seg_clean:
            return
        seg_fold = _fold_tr(seg_clean)
        if any(
            skip in seg_fold
            for skip in (
                "dogrulama reddi", "durum:", "arastirma izi", "kaynakta", "uyusmazlik",
                "aidiyet uyarisi", "secim karti", "karar bekleniyor",
            )
        ):
            return
        p_info = people[pk]
        if p_info["status"] == "missing" and _sentence_indicates_missing_info(seg_fold):
            return

        # Kişi segmenti içinde açık "Alan: Değer" satırı varsa (ör. "Görev: 11111111110") alan etiketini çıkar
        eff_field_label = str(field_label or "").strip()
        eff_seg_for_field = seg_clean
        if not eff_field_label and ":" in seg_clean and not re.search(r"\b\d{1,2}:\d{2}\b", seg_clean):
            k_cand, v_cand = seg_clean.split(":", 1)
            if _canon_person_field_key(k_cand):
                eff_field_label = k_cand.strip()
                eff_seg_for_field = v_cand.strip()
        decl_fk = _canon_person_field_key(eff_field_label) if eff_field_label else ""

        # Saat (HH:MM) ve tarihleri ayırarak rakam/tutar çıkarımı yap
        seg_no_time = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", " ", seg_clean)
        seg_no_dates = _strip_structural_ordinals_and_dates(_strip_written_dates(seg_no_time))
        seg_tckns = re.findall(r"(?<!\d)\d{11}(?!\d)", re.sub(r"(?<=\d)[\s\-]+(?=\d)", "", seg_no_dates))

        reported_tckns: set[str] = set()
        for tc in seg_tckns:
            if tc in tckn_owners and pk not in tckn_owners[tc]:
                reported_tckns.add(tc)
                _add_err(
                    f"Kişi-kimlik uyuşmazlığı: '{p_info['label']}' ile eşleştirilen '{tc}' "
                    f"T.C. Kimlik Numarası kaynakta '{_fmt_owners(tckn_owners[tc])}' kaydına ait."
                )
            elif p_info["tckns"] and tc not in p_info["tckns"] and not tc.startswith("0"):
                reported_tckns.add(tc)
                _add_err(
                    f"Kişi-kimlik uyuşmazlığı: '{p_info['label']}' ile eşleştirilen '{tc}' "
                    f"T.C. Kimlik Numarası bu kişiye ait doğrulanmış kaynak kaydıyla ({', '.join(sorted(p_info['tckns']))}) eşleşmiyor."
                )
            elif p_info["status"] == "missing" and not tc.startswith("0"):
                reported_tckns.add(tc)
                _add_err(
                    f"Kişi-kimlik uyuşmazlığı: Kaynakta kaydı bulunamayan '{p_info['label']}' "
                    f"kişisine '{tc}' kimlik numarası atanamaz."
                )

        for cn in _extract_significant_numbers(seg_no_dates):
            if cn in reported_tckns:
                continue
            if cn in number_owners and pk not in number_owners[cn]:
                _add_err(
                    f"Kişi-değer uyuşmazlığı: '{p_info['label']}' ile eşleştirilen '{cn}' değeri "
                    f"kaynakta '{_fmt_owners(number_owners[cn])}' kaydına ait."
                )
            elif p_info["status"] == "missing" and cn in number_owners:
                _add_err(
                    f"Kişi-değer uyuşmazlığı: Kaynakta kaydı bulunamayan '{p_info['label']}' "
                    f"kişisine '{cn}' değeri atanamaz."
                )

        for nv, (raw_disp, owners) in text_val_owners.items():
            if pk in owners:
                continue
            if _phrase_in_folded(nv, seg_fold):
                _add_err(
                    f"Kişi-alan uyuşmazlığı: '{p_info['label']}' ile eşleştirilen '{raw_disp}' bilgisi "
                    f"kaynakta '{_fmt_owners(owners)}' kaydına ait."
                )

        # (Kişi, Alan, Değer) üçlü doğrulaması: hücre/alan başlığı açıkça biliniyorsa değeri o alana da doğrula
        if decl_fk and p_info["status"] == "found":
            val_txt = eff_seg_for_field.strip()
            val_parts = [vp.strip() for vp in re.split(r"\s*\|\s*", val_txt) if vp.strip()] or [val_txt]
            f_entries = p_info.get("field_entries") or {}
            decl_bucket = f_entries.get(decl_fk) or {}
            for vp in val_parts:
                vp_fold = _fold_tr(vp)
                vp_clean_f = re.sub(r"\s+", " ", vp_fold).strip(" .,:;-|")
                is_placeholder = vp_clean_f in {
                    "", "-", "—", "–", "...", "…", "?", "n/a", "na", "null", "none", "yok", "bos", "belirtilmemis",
                }
                if is_placeholder or _sentence_indicates_missing_info(vp_fold):
                    continue
                vp_no_time = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", " ", vp)
                vp_no_dates = _strip_structural_ordinals_and_dates(_strip_written_dates(vp_no_time))
                vp_tckns = re.findall(r"(?<!\d)\d{11}(?!\d)", re.sub(r"(?<=\d)[\s\-]+(?=\d)", "", vp_no_dates))
                if decl_fk == "tc_kimlik_no":
                    expected_tcs = decl_bucket.get("tckns") or p_info["tckns"]
                    if expected_tcs:
                        if not vp_tckns:
                            other_fk_hit = ""
                            for o_fk, o_b in f_entries.items():
                                if o_fk == "tc_kimlik_no":
                                    continue
                                if any(
                                    _phrase_in_folded(nv, vp_fold)
                                    for nv in (o_b.get("text_values") or {})
                                ):
                                    other_fk_hit = o_fk
                                    break
                            if other_fk_hit:
                                _add_err(
                                    f"Kişi–alan–değer uyuşmazlığı: '{p_info['label']}' için '{eff_field_label}' alanına "
                                    f"yazılan '{vp}' değeri kaynakta '{_PERSON_FIELD_LABELS.get(other_fk_hit, other_fk_hit)}' alanına ait."
                                )
                            else:
                                _add_err(
                                    f"Kişi–alan–değer uyuşmazlığı: '{p_info['label']}' için '{eff_field_label}' alanına "
                                    f"yazılan '{vp}' değeri doğrulanmış T.C. Kimlik Numarası ile eşleşmiyor."
                                )
                        elif any(tc not in expected_tcs for tc in vp_tckns):
                            _add_err(
                                f"Kişi–alan–değer uyuşmazlığı: '{p_info['label']}' için '{eff_field_label}' alanındaki "
                                f"değer bu kişinin T.C. Kimlik Numarası ({', '.join(sorted(expected_tcs))}) ile eşleşmiyor."
                            )
                else:
                    # TCKN dışındaki bir alan başlığı altında TCKN yazılması (ör. Görev satırına 11111111110 yazılması)
                    decl_tcs = decl_bucket.get("tckns") or set()
                    for tc in vp_tckns:
                        if tc in (tckn_owners.keys() | p_info["tckns"]) and tc not in decl_tcs:
                            _add_err(
                                f"Kişi–alan–değer uyuşmazlığı: '{p_info['label']}' için '{eff_field_label}' alanına "
                                f"yazılan '{tc}' değeri kaynakta T.C. Kimlik Numarası alanına ait."
                            )
                    # Aynı kişinin başka bir alanının metinsel değerinin yanlış alan başlığına konması
                    decl_txts = decl_bucket.get("text_values") or {}
                    matched_other_fk = ""
                    for o_fk, o_b in f_entries.items():
                        if o_fk == decl_fk:
                            continue
                        for nv in (o_b.get("text_values") or {}):
                            if nv in decl_txts:
                                continue
                            if _phrase_in_folded(nv, vp_fold):
                                matched_other_fk = o_fk
                                break
                        if matched_other_fk:
                            break
                    if matched_other_fk:
                        _add_err(
                            f"Kişi–alan–değer uyuşmazlığı: '{p_info['label']}' için '{eff_field_label}' alanına "
                            f"yazılan '{vp}' bilgisi kaynakta '{_PERSON_FIELD_LABELS.get(matched_other_fk, matched_other_fk)}' alanına ait."
                        )
                    elif decl_fk == "bordro_ucret" and (decl_txts or decl_bucket.get("numbers")):
                        matched_bordro = any(_phrase_in_folded(exp_nv, vp_fold) for exp_nv in decl_txts)
                        if not matched_bordro:
                            raw_amts = [
                                amt
                                for rv in (decl_bucket.get("raw_values") or [])
                                for amt in _extract_signed_amount_parts(rv)
                            ]
                            vp_amts = _extract_signed_amount_parts(vp)
                            if vp_amts and raw_amts:
                                matched_bordro = all(
                                    any(
                                        va[1] == ra[1]
                                        and va[0] == ra[0]
                                        and (not va[2] or not ra[2] or va[2] == ra[2])
                                        for ra in raw_amts
                                    )
                                    for va in vp_amts
                                )
                            elif decl_bucket.get("numbers"):
                                vp_nums = set(_extract_significant_numbers(vp_no_dates))
                                matched_bordro = bool(vp_nums and (vp_nums & decl_bucket["numbers"]))
                        if not matched_bordro:
                            _add_err(
                                f"Kişi–alan–değer uyuşmazlığı: '{p_info['label']}' için '{eff_field_label}' alanına "
                                f"yazılan '{vp}' değeri kaynak kaydıyla eşleşmiyor."
                            )
                    elif decl_txts:
                        matches_expected = any(
                            _phrase_in_folded(exp_nv, vp_fold)
                            or (len(vp_clean_f) >= 4 and _phrase_in_folded(vp_clean_f, exp_nv))
                            for exp_nv in decl_txts
                        )
                        if not matches_expected:
                            _add_err(
                                f"Kişi–alan–değer uyuşmazlığı: '{p_info['label']}' için '{eff_field_label}' alanına "
                                f"yazılan '{vp}' değeri kaynak kaydıyla ({', '.join(decl_txts.values())}) eşleşmiyor."
                            )
                    elif decl_bucket.get("numbers"):
                        val_nums = set(_extract_significant_numbers(vp_no_dates))
                        if val_nums and not (val_nums & decl_bucket["numbers"]):
                            _add_err(
                                f"Kişi–alan–değer uyuşmazlığı: '{p_info['label']}' için '{eff_field_label}' alanına "
                                f"yazılan '{vp}' sayısal değeri kaynak kaydıyla eşleşmiyor."
                            )

    def _split_subclauses(sent: str) -> list[str]:
        parts = [p.strip() for p in re.split(r",\s+", sent) if p.strip()]
        out: list[str] = []
        for part in parts:
            # Sağ tarafta ayrı bir bilinen kişi adı varsa ' ve ' / ' ise ' sınırından böl
            tokens_split = re.split(r"\s+(?:ve|ise)\s+", part, flags=re.IGNORECASE)
            if len(tokens_split) > 1:
                buf = tokens_split[0]
                for nxt in tokens_split[1:]:
                    if _find_persons(_fold_tr(nxt)):
                        if buf.strip():
                            out.append(buf.strip())
                        buf = nxt
                    else:
                        buf = f"{buf} ve {nxt}"
                if buf.strip():
                    out.append(buf.strip())
            else:
                out.append(part)
        return out

    def _split_md_table_cells(md_line: str) -> list[str]:
        inner = md_line.strip()
        if inner.startswith("|"):
            inner = inner[1:]
        if inner.endswith("|"):
            inner = inner[:-1]
        return [c.strip() for c in re.split(r"(?<!\\)\|", inner)]

    active_heading_pk: Optional[str] = None
    table_col_pks: dict[int, str] = {}
    table_col_headers: list[str] = []
    for raw_line in clean_ans.splitlines():
        line = raw_line.strip()
        if not line:
            table_col_pks = {}
            table_col_headers = []
            continue
        m_hdr = re.match(r"^#{1,6}\s*(?:\d+\.\s*)?(.+)$", line)
        if m_hdr:
            table_col_pks = {}
            table_col_headers = []
            h_txt = m_hdr.group(1).strip()
            h_pks = _find_persons(_fold_tr(h_txt))
            if len(h_pks) == 1:
                active_heading_pk = h_pks[0][2]
            else:
                active_heading_pk = None
            if any(sep in h_txt for sep in (":", "—")) and len(h_pks) == 1:
                _check_segment(h_pks[0][2], h_txt)
            continue

        if line.startswith("|"):
            if re.fullmatch(r"[\s|:-]+", line):
                continue
            raw_cells = _split_md_table_cells(line)
            cell_pks = [[pk for _, _, pk in _find_persons(_fold_tr(c))] for c in raw_cells]
            row_pks: list[str] = []
            for pks in cell_pks:
                for pk in pks:
                    if pk not in row_pks:
                        row_pks.append(pk)
            col_header_map = {
                idx: pks[0]
                for idx, pks in enumerate(cell_pks)
                if len(pks) == 1 and not re.search(r"\d{4,}", raw_cells[idx])
            }
            if len(row_pks) >= 2 and len(col_header_map) >= 2 and len(set(col_header_map.values())) >= 2:
                table_col_pks = col_header_map
                table_col_headers = list(raw_cells)
                continue
            if table_col_pks:
                non_person_cells = [raw_cells[i] for i in range(len(raw_cells)) if i not in table_col_pks and raw_cells[i]]
                row_field_lbl = next((c for c in non_person_cells if _canon_person_field_key(c)), "")
                if not row_field_lbl and non_person_cells:
                    row_field_lbl = " | ".join(non_person_cells)
                for col_idx, target_pk in table_col_pks.items():
                    cell_val = raw_cells[col_idx] if col_idx < len(raw_cells) else ""
                    if cell_val:
                        _check_segment(target_pk, cell_val, field_label=row_field_lbl)
                continue
            if len(row_pks) == 1:
                target_pk = row_pks[0]
                person_col_idxs = {idx for idx, pks in enumerate(cell_pks) if target_pk in pks}
                for col_idx, cell in enumerate(raw_cells):
                    if col_idx in person_col_idxs or not cell:
                        continue
                    hdr_lbl = table_col_headers[col_idx] if col_idx < len(table_col_headers) else ""
                    _check_segment(target_pk, cell, field_label=hdr_lbl)
                continue
            if not row_pks:
                if active_heading_pk is not None and len(raw_cells) == 2 and _canon_person_field_key(raw_cells[0]):
                    _check_segment(active_heading_pk, raw_cells[1], field_label=raw_cells[0])
                elif active_heading_pk is not None and table_col_headers:
                    for col_idx, cell in enumerate(raw_cells):
                        if cell:
                            hdr_lbl = table_col_headers[col_idx] if col_idx < len(table_col_headers) else ""
                            _check_segment(active_heading_pk, cell, field_label=hdr_lbl)
                else:
                    table_col_headers = list(raw_cells)
                continue

        table_col_pks = {}
        table_col_headers = []
        body_line = re.sub(r"^(?:[-*•]\s+|\d+[.)]\s+)", "", line).strip()
        if not body_line:
            continue

        for sent in _SAFE_ABBREV_SENT_SPLIT_RE.split(body_line):
            sent_s = sent.strip()
            if not sent_s:
                continue
            sent_active_pk: Optional[str] = None
            for sub in _split_subclauses(sent_s):
                sub_f = _fold_tr(sub)
                p_spans = _find_persons(sub_f)
                if len(p_spans) >= 2:
                    if any(w in sub_f for w in ("toplam", "fark", "ikisinin", "birlikte", "genel toplam")):
                        sent_active_pk = None
                        continue
                    # Pozisyon bazlı dilimleme: her kişi span'ı bir sonraki kişi span'ına kadar kendi değerlerini taşır
                    slice_src = sub if len(sub_f) == len(sub) else sub_f
                    for idx_p, (st_p, _en_p, pk) in enumerate(p_spans):
                        slice_end = p_spans[idx_p + 1][0] if idx_p + 1 < len(p_spans) else len(slice_src)
                        # İlk kişiden önce değer varsa ve 'aittir/ait' kalıbı varsa kontrol et
                        slice_start = 0 if (idx_p == 0 and re.search(r"\b(?:ait(?:tir)?|numarali)\b", sub_f[:slice_end])) else st_p
                        _check_segment(pk, slice_src[slice_start:slice_end])
                    sent_active_pk = p_spans[-1][2]
                elif len(p_spans) == 1:
                    pk = p_spans[0][2]
                    sent_active_pk = pk
                    _check_segment(pk, sub)
                else:
                    if sent_active_pk is not None:
                        if not any(clk_w in sub_f for clk_w in ("saat", "europe/istanbul", "utc", "sistem saati", "bugunun tarihi")):
                            _check_segment(sent_active_pk, sub)
                    elif active_heading_pk is not None:
                        _check_segment(active_heading_pk, sub)

    return errors


_EMPTY_CELL_PLACEHOLDERS = frozenset({
    "", "-", "—", "–", "...", "…", "?", "n/a", "na", "null", "none", "yok", "bos", "belirtilmemis",
})

_NON_PERSON_QUESTION_WORDS = frozenset({
    "saat", "kac", "bugun", "tarih", "tarihi", "nedir", "nelerdir", "kimdir", "kimlerdir",
    "bilgi", "bilgisi", "bilgileri", "bilgilerini", "tckn", "tc", "kimlik", "numara",
    "numarasi", "numaralari", "gorev", "gorevi", "gorevleri", "unvan", "unvani",
    "unvanlari", "bordro", "maas", "ucret", "sgk", "sicil", "tablo", "liste", "listele",
    "sutun", "satir", "belge", "belgesi", "dosya", "dosyasi", "arsiv", "arsivde",
    "istanbul", "ankara", "izmir", "bursa", "edirne", "konya", "turkiye", "europe",
    "muze", "muzesi", "cami", "camii", "camisi", "okul", "belediye", "belediyesi",
    "sirket", "sirketi", "proje", "santiye", "pdf", "excel", "xlsx", "alan", "alani",
    "jeoloji", "muhendisi", "saha", "teknisyeni", "sefi", "su", "an", "simdi",
})


def _extract_person_names_from_question(question: str) -> list[str]:
    """Kişi araştırması yapılan bir soruda açıkça istenen kişi adlarını çıkarır."""
    raw = str(question or "").strip()
    if not raw:
        return []

    found: list[str] = []
    seen_pks: set[str] = set()

    def _add_candidate(cand: str) -> None:
        c = re.sub(
            r"['’](?:n[ıiuü]n|[ıiuü]n|n[ıiuü]|y[ıiuü]|a|e|da|de|ta|te)$",
            "",
            str(cand or "").strip(" .,:;-()[]{}\"'?!"),
            flags=re.IGNORECASE,
        ).strip()
        if not c or any(ch.isdigit() for ch in c):
            return
        words = [w.strip(".,;:-()") for w in c.split() if w.strip(".,;:-()")]
        if len(words) < 2 or len(words) > 4:
            return
        folded_words = [_fold_tr(w) for w in words]
        if any(len(fw) < 2 or not re.fullmatch(r"[a-z]+", fw) for fw in folded_words):
            return
        if any(fw in _NON_PERSON_QUESTION_WORDS or fw in _ROW_META_LABELS for fw in folded_words):
            return
        pk = " ".join(folded_words)
        if pk not in seen_pks:
            seen_pks.add(pk)
            found.append(c)

    # 1) Numaralı veya satır başı listeler (ör. "1. Ahmet Yılmaz\n2. Mehmet Demir")
    for ln in raw.splitlines():
        m_num = re.match(r"^\s*(?:\d{1,3}\s*[.)\-:]|[-*•])\s+(.+)$", ln)
        if m_num:
            seg = re.split(r"\s+[|\-/—–]\s+|\s*[,;:]\s*|\(", m_num.group(1), maxsplit=1)[0]
            _add_candidate(seg)

    # 2) Satır içi virgül / "ve" / "ile" kişi listeleri (yüklem öncesindeki kısım)
    head = re.split(
        r"\b(?:t\.?\s*c\.?\s*kimlik|tckn|kimlik|kimdir|kimlerdir|g[oö]rev\w*|[uü]nvan\w*|"
        r"bilgi\w*|profil\w*|bordro\w*|maa[şs]\w*|[üu]cret\w*|hakk[ıi]nda|nedir|nelerdir|ka[çc]t[ıi]r)\b",
        raw,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    head = re.sub(
        r"^(?:bana|l[üu]tfen|acaba|ar[şs]ivde(?:ki)?|[şs]u|bu|a[şs]a[ğg][ıi]daki)\s+",
        "",
        head.strip(),
        flags=re.IGNORECASE,
    ).strip(" ,;:-.")
    for part in re.split(r"\s*(?:,|;|\n|\bve\b|\bile\b)\s*", head, flags=re.IGNORECASE):
        part_s = part.strip(" .,:;-?!")
        if part_s:
            _add_candidate(part_s)

    return found


def detect_person_request_coverage_issues(
    question: str,
    answer: str,
    *,
    person_records: Optional[Sequence[dict[str, Any]]] = None,
    requested_persons: Sequence[str] = (),
    requested_field: str = "",
    evidence_entries: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """İstenen kişi–alan hedeflerinin nihai yanıtta eksiksiz ve boş hücresiz cevaplandığını denetler.

    - Kayıtta doğrulanan/bulunan bir kişinin tamamen atlanması, tablo hücresinin boş/yer tutucu bırakılması
      veya değerin yanlış alan başlığı altına yazılması kapsam hatası (`errors`) üretir; yanıt `completed` / `verified=True` sayılamaz.
    - Arşivde gerçekten kaydı olmayan (`incelenen kaynaklarda bulunamadı` / `okunamadı`) kişi ayrı
      `genuinely_missing_persons` listesinde tutulur; dürüstçe eksik bildirildiyse kapsam hatası üretmez.
    """
    records = [r for r in (person_records or ()) if isinstance(r, dict)]
    req_list = [str(p or "").strip() for p in (requested_persons or ()) if str(p or "").strip()]
    if not records and not req_list:
        return {
            "applicable": False,
            "complete": True,
            "missing_found_persons": [],
            "empty_cell_persons": [],
            "unsearched_question_persons": [],
            "omitted_missing_persons": [],
            "genuinely_missing_persons": [],
            "errors": [],
            "warnings": [],
        }

    def _norm_pname(name: str) -> str:
        toks = [t for t in re.findall(r"[a-z]+", _fold_tr(name)) if len(t) >= 2]
        return " ".join(toks).strip()

    targets: dict[str, dict[str, Any]] = {}

    def _ensure_target(raw_nm: str) -> Optional[str]:
        nm = str(raw_nm or "").strip()
        pk = _norm_pname(nm)
        toks = pk.split()
        if len(toks) < 2:
            return None
        if pk not in targets:
            targets[pk] = {
                "label": nm,
                "tokens": toks,
                "status": "unsearched",
                "requested_field": str(requested_field or "").strip(),
                "tckns": set(),
                "field_values": [],
                "claims": {},
            }
        return pk

    def _scan_cov_kv(pk: str, txt: str) -> None:
        info = targets[pk]
        for ln in str(txt or "").splitlines():
            segs = [sg.strip() for sg in ln.split("|")] if "|" in ln else [ln.strip()]
            for sg in segs:
                if ":" not in sg:
                    continue
                k_raw, v_raw = sg.split(":", 1)
                v_clean = v_raw.strip()
                if not v_clean or "belirsiz" in _fold_tr(v_clean) or "kullanici beyani" in _fold_tr(v_clean):
                    continue
                k_f = _fold_tr(k_raw).strip(" *-_")
                if not k_f or k_f in _ROW_META_LABELS:
                    continue
                if any(rk in k_f for rk in _PERSON_SECONDARY_ROLE_KEY_WORDS) and not any(
                    ok_k in k_f for ok_k in ("gorev", "unvan")
                ):
                    continue
                canon_fk = _canon_person_field_key(k_f)
                if not canon_fk:
                    continue
                if canon_fk == "tc_kimlik_no":
                    for tc in re.findall(r"(?<!\d)\d{11}(?!\d)", re.sub(r"[\s\-]+", "", v_clean)):
                        info["tckns"].add(tc)
                        if tc not in info["claims"].setdefault("tc_kimlik_no", []):
                            info["claims"]["tc_kimlik_no"].append(tc)
                else:
                    lst = info["claims"].setdefault(canon_fk, [])
                    if v_clean not in lst:
                        lst.append(v_clean)

    for rec in records:
        pk = _ensure_target(str(rec.get("person_name") or ""))
        if not pk:
            continue
        info = targets[pk]
        if rec.get("requested_field"):
            info["requested_field"] = str(rec.get("requested_field") or "").strip()
        r_stat_f = _fold_tr(str(rec.get("status") or ""))
        claims_map = rec.get("claims") or (rec.get("read_scope") or {}).get("claims") or {}
        has_claims = isinstance(claims_map, dict) and any(bool(v) for v in claims_map.values())
        fv = str(rec.get("field_value") or "").strip()

        if any(k in r_stat_f for k in ("celisk", "conflict")):
            info["status"] = "conflict"
        elif any(k in r_stat_f for k in ("bulunamadi", "okunamadi", "kontrol edilmedi", "not_found", "unreadable", "unchecked")):
            if info["status"] == "unsearched":
                info["status"] = "missing"
        elif any(k in r_stat_f for k in ("dogrulandi", "kullanici beyani", "verified", "user_declared")):
            info["status"] = "found"
        elif "kismi" in r_stat_f or "partial" in r_stat_f:
            info["status"] = "found" if (fv or has_claims) else "missing"
        elif fv or has_claims:
            info["status"] = "found"

        if fv:
            info["field_values"].append(fv)
            for tc in re.findall(r"(?<!\d)\d{11}(?!\d)", re.sub(r"[\s\-]+", "", fv)):
                if not tc.startswith("0") or info["requested_field"] == "tc_kimlik_no":
                    info["tckns"].add(tc)
        if isinstance(claims_map, dict):
            for fkey, clist in claims_map.items():
                canon_fkey = _canon_person_field_key(str(fkey)) or str(fkey)
                for c_item in (clist or []):
                    if not isinstance(c_item, dict):
                        continue
                    cv = str(c_item.get("value") or "").strip()
                    if not cv:
                        continue
                    lst = info["claims"].setdefault(canon_fkey, [])
                    if cv not in lst:
                        lst.append(cv)
                    if canon_fkey == "tc_kimlik_no":
                        for tc in re.findall(r"(?<!\d)\d{11}(?!\d)", re.sub(r"[\s\-]+", "", cv)):
                            info["tckns"].add(tc)
                    ctx_ex = str(c_item.get("context_excerpt") or c_item.get("excerpt") or "").strip()
                    if ctx_ex:
                        _scan_cov_kv(pk, ctx_ex)
        if info["status"] == "found":
            for cand in (rec.get("candidates") or []):
                if isinstance(cand, dict) and str(cand.get("value") or "").strip() == fv:
                    c_ex = str(cand.get("excerpt") or "").strip()
                    if c_ex:
                        _scan_cov_kv(pk, c_ex)

    for ent in (evidence_entries or ()):
        if not isinstance(ent, dict) or ent.get("is_delegated_summary"):
            continue
        if str(ent.get("source_type") or "") == "clock":
            continue
        p_nm = str(ent.get("person_name") or ent.get("entity") or "").strip()
        if not p_nm:
            continue
        pk = _norm_pname(p_nm)
        if pk in targets and targets[pk]["status"] == "found":
            ev_txt = "\n".join(
                str(x)
                for x in (ent.get("text") or ent.get("content") or ent.get("snippet") or "", ent.get("excerpt") or "")
                if x
            )
            if ev_txt:
                _scan_cov_kv(pk, ev_txt)

    for rp in req_list:
        _ensure_target(rp)

    for q_nm in _extract_person_names_from_question(question):
        _ensure_target(q_nm)

    if not targets:
        return {
            "applicable": False,
            "complete": True,
            "missing_found_persons": [],
            "empty_cell_persons": [],
            "unsearched_question_persons": [],
            "omitted_missing_persons": [],
            "genuinely_missing_persons": [],
            "errors": [],
            "warnings": [],
        }

    person_patterns: list[tuple[str, re.Pattern[str]]] = []
    for pk, inf in sorted(targets.items(), key=lambda kv: -len(kv[1]["tokens"])):
        pat_s = r"\b" + r"\s+".join(re.escape(t) for t in inf["tokens"]) + r"(?:['’]?[a-z]+)?\b"
        person_patterns.append((pk, re.compile(pat_s)))

    def _find_persons(folded_txt: str) -> list[tuple[int, int, str]]:
        spans: list[tuple[int, int, str]] = []
        used_ranges: list[tuple[int, int]] = []
        for pk, pat in person_patterns:
            for m in pat.finditer(folded_txt):
                st, en = m.start(), m.end()
                if any(not (en <= us or st >= ue) for us, ue in used_ranges):
                    continue
                used_ranges.append((st, en))
                spans.append((st, en, pk))
        spans.sort(key=lambda x: x[0])
        return spans

    clean_ans = re.sub(r"\s*—\s*\[[^]]+]\(#source:[^)]+\)(?:\s*·\s*[^\n|]+)?", "", answer or "")
    clean_ans = re.sub(r"\[([^]]+)]\(#source:[^)]+\)", "", clean_ans)
    clean_ans = re.sub(r"\[\s*\d+(?:\s*[-,–]\s*\d+)*\s*]", "", clean_ans)
    clean_ans = clean_ans.replace("**", "").replace("__", "")
    ans_fold = _fold_tr(clean_ans)

    def _split_md_table_cells(md_line: str) -> list[str]:
        inner = md_line.strip()
        if inner.startswith("|"):
            inner = inner[1:]
        if inner.endswith("|"):
            inner = inner[:-1]
        return [c.strip() for c in re.split(r"(?<!\\)\|", inner)]

    def _is_empty_cell(val: str) -> bool:
        v_clean = re.sub(r"[\s*_`]+", "", _fold_tr(val)).strip()
        return v_clean in _EMPTY_CELL_PLACEHOLDERS

    col_cells: dict[str, list[tuple[str, str]]] = {pk: [] for pk in targets}
    row_cells: dict[str, list[tuple[str, str]]] = {pk: [] for pk in targets}
    person_lines: dict[str, list[str]] = {pk: [] for pk in targets}
    person_field_texts: dict[str, dict[str, list[str]]] = {pk: {} for pk in targets}
    person_unlabeled_texts: dict[str, list[str]] = {pk: [] for pk in targets}

    def _record_person_text(pk: str, lbl: str, val: str) -> None:
        if not val:
            return
        person_lines[pk].append(f"{lbl}: {val}" if lbl else val)
        fk = _canon_person_field_key(lbl) if lbl else ""
        if fk:
            person_field_texts[pk].setdefault(fk, []).append(val)
        else:
            person_unlabeled_texts[pk].append(val)

    table_col_pks: dict[int, str] = {}
    table_col_headers: list[str] = []
    active_heading_pk: Optional[str] = None

    for raw_line in clean_ans.splitlines():
        line = raw_line.strip()
        if not line:
            table_col_pks = {}
            table_col_headers = []
            continue
        m_hdr = re.match(r"^#{1,6}\s*(?:\d+\.\s*)?(.+)$", line)
        if m_hdr:
            table_col_pks = {}
            table_col_headers = []
            h_txt = m_hdr.group(1).strip()
            h_pks = _find_persons(_fold_tr(h_txt))
            active_heading_pk = h_pks[0][2] if len(h_pks) == 1 else None
            if len(h_pks) == 1:
                _record_person_text(h_pks[0][2], "", h_txt)
            continue
        if line.startswith("|"):
            if re.fullmatch(r"[\s|:-]+", line):
                continue
            raw_cells = _split_md_table_cells(line)
            cell_pks = [[pk for _, _, pk in _find_persons(_fold_tr(c))] for c in raw_cells]
            row_pks: list[str] = []
            for pks in cell_pks:
                for pk in pks:
                    if pk not in row_pks:
                        row_pks.append(pk)
            col_header_map = {
                idx: pks[0]
                for idx, pks in enumerate(cell_pks)
                if len(pks) == 1 and not re.search(r"\d{4,}", raw_cells[idx])
            }
            if len(row_pks) >= 2 and len(col_header_map) >= 2 and len(set(col_header_map.values())) >= 2:
                table_col_pks = col_header_map
                table_col_headers = list(raw_cells)
                continue
            if table_col_pks:
                non_person_cells = [raw_cells[i] for i in range(len(raw_cells)) if i not in table_col_pks and raw_cells[i]]
                row_lbl = next((c for c in non_person_cells if _canon_person_field_key(c)), "")
                if not row_lbl and non_person_cells:
                    row_lbl = " | ".join(non_person_cells)
                for col_idx, target_pk in table_col_pks.items():
                    cell_val = raw_cells[col_idx] if col_idx < len(raw_cells) else ""
                    col_cells[target_pk].append((row_lbl, cell_val))
                    _record_person_text(target_pk, row_lbl, cell_val)
                continue
            if len(row_pks) == 1:
                target_pk = row_pks[0]
                person_col_idxs = {idx for idx, pks in enumerate(cell_pks) if target_pk in pks}
                for col_idx, cell_val in enumerate(raw_cells):
                    if col_idx in person_col_idxs:
                        continue
                    hdr_lbl = table_col_headers[col_idx] if col_idx < len(table_col_headers) else ""
                    row_cells[target_pk].append((hdr_lbl, cell_val))
                    _record_person_text(target_pk, hdr_lbl, cell_val)
                continue
            if not row_pks:
                if active_heading_pk is not None and len(raw_cells) == 2 and _canon_person_field_key(raw_cells[0]):
                    col_cells[active_heading_pk].append((raw_cells[0], raw_cells[1]))
                    _record_person_text(active_heading_pk, raw_cells[0], raw_cells[1])
                else:
                    table_col_headers = list(raw_cells)
                continue

        table_col_pks = {}
        table_col_headers = []
        ln_pks = _find_persons(_fold_tr(line))
        if len(ln_pks) == 1:
            if ":" in line and not re.search(r"\b\d{1,2}:\d{2}\b", line):
                k_ln, v_ln = line.split(":", 1)
                if _canon_person_field_key(k_ln):
                    _record_person_text(ln_pks[0][2], k_ln, v_ln.strip())
                else:
                    _record_person_text(ln_pks[0][2], "", line)
            else:
                _record_person_text(ln_pks[0][2], "", line)
        elif len(ln_pks) >= 2:
            ln_f = _fold_tr(line)
            slice_src = line if len(ln_f) == len(line) else ln_f
            for idx_p, (st_p, _en_p, pk) in enumerate(ln_pks):
                slice_end = ln_pks[idx_p + 1][0] if idx_p + 1 < len(ln_pks) else len(slice_src)
                _record_person_text(pk, "", slice_src[st_p:slice_end])
        elif active_heading_pk is not None:
            if ":" in line and not re.search(r"\b\d{1,2}:\d{2}\b", line):
                k_ln, v_ln = line.split(":", 1)
                if _canon_person_field_key(k_ln):
                    _record_person_text(active_heading_pk, k_ln, v_ln.strip())
                else:
                    _record_person_text(active_heading_pk, "", line)
            else:
                _record_person_text(active_heading_pk, "", line)

    q_fold = _fold_tr(question or "")
    q_asks_tckn = any(k in q_fold for k in ("t.c", "tckn", "tc kimlik", "kimlik no", "kimlik numara"))
    q_asks_role = any(k in q_fold for k in ("gorev", "unvan", "meslek", "pozisyon"))

    missing_found_persons: list[str] = []
    empty_cell_persons: list[str] = []
    unsearched_question_persons: list[str] = []
    omitted_missing_persons: list[str] = []
    genuinely_missing_persons: list[str] = []
    errors: list[str] = []
    warnings: list[str] = []

    all_ans_pks = {pk for _, _, pk in _find_persons(ans_fold)}

    for pk, info in targets.items():
        lbl = info["label"]
        st = info["status"]
        if st == "conflict":
            continue
        if st == "unsearched":
            unsearched_question_persons.append(lbl)
            errors.append(
                f"İstek kapsamı eksik: '{lbl}' soruda/araç isteğinde yer aldığı halde kişi araştırması tamamlanmadı."
            )
            continue
        if st == "missing":
            genuinely_missing_persons.append(lbl)
            if pk not in all_ans_pks:
                omitted_missing_persons.append(lbl)
                warnings.append(f"Kaynakta kaydı bulunamayan '{lbl}' yanıtta açıkça belirtilmedi.")
            continue

        # st == "found":
        if pk not in all_ans_pks:
            missing_found_persons.append(lbl)
            errors.append(f"Kapsam eksikliği: Kaynakta doğrulanan '{lbl}' nihai yanıtta yer almadı.")
            continue

        c_list = col_cells.get(pk) or []
        r_list = row_cells.get(pk) or []
        has_empty_table_gap = False
        if c_list and all(_is_empty_cell(val) for _, val in c_list):
            has_empty_table_gap = True
        elif r_list and all(_is_empty_cell(val) for _, val in r_list):
            has_empty_table_gap = True
        else:
            # İstenen alan satırı/sütunu tabloda yer alıyorsa kendi hücresi boş olamaz
            for field_hdr, val in (c_list + r_list):
                fh_f = _fold_tr(field_hdr)
                if not fh_f:
                    continue
                is_req_tckn_cell = (info["requested_field"] == "tc_kimlik_no" or q_asks_tckn) and any(
                    k in fh_f for k in ("t.c", "tckn", "kimlik")
                )
                is_req_role_cell = q_asks_role and any(k in fh_f for k in ("gorev", "unvan"))
                if (is_req_tckn_cell or is_req_role_cell) and _is_empty_cell(val):
                    has_empty_table_gap = True
                    break

        if has_empty_table_gap:
            empty_cell_persons.append(lbl)
            errors.append(f"Kapsam eksikliği: '{lbl}' için tablo hücresi boş veya eksik bırakıldı.")
            continue

        f_texts = person_field_texts.get(pk) or {}
        u_texts = person_unlabeled_texts.get(pk) or []
        has_structured_fields = bool(f_texts)

        if (info["requested_field"] == "tc_kimlik_no" or q_asks_tckn) and info["tckns"]:
            # Alan etiketli bir TCKN satırı/sütunu varsa YALNIZCA o alandaki hücreleri denetle (başka alana konan TCKN sayılmaz!)
            if "tc_kimlik_no" in f_texts:
                tc_scope_txt = "\n".join(f_texts["tc_kimlik_no"])
            elif has_structured_fields:
                tc_scope_txt = "\n".join(u_texts)
            else:
                tc_scope_txt = "\n".join(person_lines.get(pk) or [])
            tc_scope_digits = re.sub(r"(?<=\d)[\s\-]+(?=\d)", "", tc_scope_txt)
            if not any(tc in tc_scope_digits for tc in info["tckns"]):
                missing_found_persons.append(lbl)
                errors.append(
                    f"Kapsam eksikliği: Kaynakta doğrulanan '{lbl}' için istenen T.C. Kimlik Numarası kendi alanında verilmedi."
                )
                continue

        if q_asks_role:
            role_vals = (
                list(info["claims"].get("gorev_unvan") or [])
                + list(info["claims"].get("gorev") or [])
                + list(info["claims"].get("unvan") or [])
            )
            if role_vals:
                if "gorev_unvan" in f_texts:
                    role_scope_fold = _fold_tr("\n".join(f_texts["gorev_unvan"]))
                elif has_structured_fields:
                    role_scope_fold = _fold_tr("\n".join(u_texts))
                else:
                    role_scope_fold = _fold_tr("\n".join(person_lines.get(pk) or []))
                if not any(_fold_tr(rv) in role_scope_fold for rv in role_vals if len(_fold_tr(rv)) >= 3):
                    missing_found_persons.append(lbl)
                    errors.append(
                        f"Kapsam eksikliği: Kaynakta doğrulanan '{lbl}' için istenen görev/ünvan bilgisi kendi alanında verilmedi."
                    )
                    continue

    return {
        "applicable": True,
        "complete": not errors and not omitted_missing_persons,
        "missing_found_persons": missing_found_persons,
        "empty_cell_persons": empty_cell_persons,
        "unsearched_question_persons": unsearched_question_persons,
        "omitted_missing_persons": omitted_missing_persons,
        "genuinely_missing_persons": genuinely_missing_persons,
        "errors": errors,
        "warnings": warnings,
    }


def build_verified_person_table_markdown(
    person_records: Optional[Sequence[dict[str, Any]]] = None,
    evidence_entries: Sequence[dict[str, Any]] = (),
    *,
    requested_field: str = "",
) -> str:
    """Doğrulanmış kişi kayıtlarından kişi, alan ve değerleri tutarlı Markdown tablosu olarak üretir."""
    records = [r for r in (person_records or ()) if isinstance(r, dict)]
    if not records:
        return ""

    ordered_fields = (
        "tc_kimlik_no",
        "gorev_unvan",
        "sgk_sicil_no",
        "santiye_proje",
        "dogum_tarihi",
        "dogum_yeri",
        "baba_adi",
        "anne_adi",
        "egitim_tarihi",
        "ise_giris_tarihi",
        "isten_ayrilis_tarihi",
        "calisma_durumu",
        "bordro_ucret",
    )

    def _norm_pname(name: str) -> str:
        toks = [t for t in re.findall(r"[a-z]+", _fold_tr(name)) if len(t) >= 2]
        return " ".join(toks).strip()

    ev_by_pk: dict[str, list[dict[str, Any]]] = {}
    for ent in (evidence_entries or ()):
        if not isinstance(ent, dict) or ent.get("is_delegated_summary") or ent.get("source_type") == "clock":
            continue
        p_nm = str(ent.get("person_name") or ent.get("entity") or "").strip()
        pk = _norm_pname(p_nm)
        if pk:
            ev_by_pk.setdefault(pk, []).append(ent)

    parsed_rows: list[dict[str, Any]] = []
    present_fields: list[str] = []

    def _add_field_val(fdict: dict[str, list[str]], fk: str, val: str) -> None:
        v = str(val or "").strip()
        if not fk or not v:
            return
        lst = fdict.setdefault(fk, [])
        if v not in lst:
            lst.append(v)
        if fk not in present_fields:
            present_fields.append(fk)

    def _scan_kv_into(
        fdict: dict[str, list[str]],
        person_label: str,
        txt: str,
        *,
        skip_fields: AbstractSet[str] = frozenset(),
    ) -> None:
        raw_lines = str(txt or "").splitlines()
        block_held_sec: set[str] = set()
        for bln in raw_lines:
            if "|" in bln or ":" not in bln:
                continue
            bk_raw, bv_raw = bln.split(":", 1)
            bk_f = _fold_tr(bk_raw).strip(" *-_")
            b_attr = any(
                ak in bk_f
                for ak in (
                    "dogum", "ucret", "maas", "tutar", "tc", "kimlik", "sgk", "sicil",
                    "tarih", "gorev", "unvan", "santiye", "proje", "baba", "anne",
                    "para", "birim", "donem", "calisma",
                )
            )
            if not b_attr and _text_mentions_person(person_label, bv_raw):
                for rk in _PERSON_SECONDARY_ROLE_KEY_WORDS:
                    if rk in bk_f:
                        block_held_sec.add(rk)

        for ln in raw_lines:
            segs = [sg.strip() for sg in ln.split("|")] if "|" in ln else [ln.strip()]
            kv_segs: list[tuple[str, str, str]] = []
            for sg in segs:
                if ":" not in sg:
                    continue
                k_raw, v_raw = sg.split(":", 1)
                k_f = _fold_tr(k_raw).strip(" *-_")
                if not k_f or k_f in _ROW_META_LABELS:
                    continue
                kv_segs.append((k_raw, k_f, v_raw))

            held_sec_roles: set[str] = set(block_held_sec)
            holds_primary = False
            foreign_primary = False
            if "|" in ln:
                for _kr, kf, vr in kv_segs:
                    is_attr_col = any(
                        ak in kf
                        for ak in (
                            "dogum", "ucret", "maas", "tutar", "tc", "kimlik", "sgk", "sicil",
                            "tarih", "gorev", "unvan", "santiye", "proje", "baba", "anne",
                            "para", "birim", "donem", "calisma",
                        )
                    )
                    if is_attr_col or len(_norm_pname(vr).split()) < 2:
                        continue
                    sec_hits = [rk for rk in _PERSON_SECONDARY_ROLE_KEY_WORDS if rk in kf]
                    if _text_mentions_person(person_label, vr):
                        if sec_hits:
                            held_sec_roles.update(sec_hits)
                        else:
                            holds_primary = True
                    else:
                        if not sec_hits:
                            foreign_primary = True

            for k_raw, k_f, v_raw in kv_segs:
                sec_in_key = [rk for rk in _PERSON_SECONDARY_ROLE_KEY_WORDS if rk in k_f]
                if sec_in_key:
                    if not any(rk in held_sec_roles for rk in sec_in_key):
                        continue
                elif "|" in ln and foreign_primary and not holds_primary:
                    continue
                canon_fk = _canon_person_field_key(k_raw)
                if canon_fk and canon_fk not in skip_fields:
                    _add_field_val(fdict, canon_fk, v_raw.strip())

    for rec in records:
        p_nm = str(rec.get("person_name") or "").strip()
        if not p_nm:
            continue
        pk = _norm_pname(p_nm)
        fvals: dict[str, list[str]] = {}
        r_stat = str(rec.get("status") or "").strip() or "kontrol edildi"
        st_f = _fold_tr(r_stat)
        is_missing = any(k in st_f for k in ("bulunamadi", "okunamadi", "kontrol edilmedi", "not_found", "unreadable", "unchecked"))

        if not is_missing and rec.get("field_value"):
            rf = str(rec.get("requested_field") or requested_field or "").strip()
            rf_canon = _canon_person_field_key(rf) or ("tc_kimlik_no" if rf == "tc_kimlik_no" else "")
            if rf_canon:
                _add_field_val(fvals, rf_canon, str(rec["field_value"]))
        claims_map = rec.get("claims") or (rec.get("read_scope") or {}).get("claims") or {}
        structured_claim_fields: set[str] = set()
        if not is_missing and isinstance(claims_map, dict):
            for fkey, clist in claims_map.items():
                cfk = _canon_person_field_key(str(fkey)) or (str(fkey) if str(fkey) in _PERSON_FIELD_LABELS else "")
                for c_item in (clist or []):
                    if not isinstance(c_item, dict):
                        continue
                    cv = str(c_item.get("value") or "").strip()
                    if cv and cfk:
                        _add_field_val(fvals, cfk, cv)
                        structured_claim_fields.add(cfk)
            for fkey, clist in claims_map.items():
                for c_item in (clist or []):
                    if not isinstance(c_item, dict):
                        continue
                    c_ex = str(c_item.get("context_excerpt") or c_item.get("excerpt") or "").strip()
                    if c_ex:
                        _scan_kv_into(fvals, p_nm, c_ex, skip_fields=structured_claim_fields)
        if not is_missing:
            for cand in (rec.get("candidates") or []):
                if isinstance(cand, dict) and str(cand.get("value") or "").strip() == str(rec.get("field_value") or "").strip():
                    c_ex = str(cand.get("excerpt") or "").strip()
                    if c_ex:
                        _scan_kv_into(fvals, p_nm, c_ex, skip_fields=structured_claim_fields)
            for ent in ev_by_pk.get(pk, []):
                _scan_kv_into(
                    fvals,
                    p_nm,
                    str(ent.get("text") or ent.get("excerpt") or ""),
                    skip_fields=structured_claim_fields,
                )

        src_fn = str(rec.get("source_file_name") or "").strip()
        if not src_fn and isinstance(claims_map, dict):
            for clist in claims_map.values():
                for c_item in (clist or []):
                    if isinstance(c_item, dict) and c_item.get("file_name"):
                        src_fn = str(c_item["file_name"])
                        break
                if src_fn:
                    break
        parsed_rows.append({
            "person_name": p_nm,
            "fields": fvals,
            "status": r_stat,
            "source": src_fn or "—",
        })

    if not parsed_rows:
        return ""
    cols = [fk for fk in ordered_fields if fk in present_fields] + [
        fk for fk in present_fields if fk not in ordered_fields
    ]
    if not cols and requested_field:
        rf_c = _canon_person_field_key(requested_field)
        if rf_c:
            cols = [rf_c]

    headers = ["Kişi"] + [_PERSON_FIELD_LABELS.get(c, c) for c in cols] + ["Durum", "Kaynak"]
    lines = [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join(["---"] * len(headers)) + "|",
    ]
    for row in parsed_rows:
        vals = [", ".join(row["fields"].get(c) or []) or "—" for c in cols]
        cells = [row["person_name"]] + vals + [row["status"], row["source"]]
        lines.append("| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |")
    return "\n".join(lines)


_CURR_TOKEN_SIGN_RE = r"(?:[₺€$]|(?<![A-Za-zÇĞİÖŞÜçğıöşü])(?:TL|TRY|EUR|EURO|USD|DOLAR)(?![A-Za-zÇĞİÖŞÜçğıöşü]))"
_SIGNED_AMT_PARTS_RE = re.compile(
    rf"(?<![A-Za-zÇĞİÖŞÜçğıöşü0-9.,/])"
    rf"(?:([-+])\s*)?"
    rf"(?:({_CURR_TOKEN_SIGN_RE})\s*)?"
    rf"(?:([-+])\s*)?"
    rf"((?:\d{{1,3}}(?:[.,]\d{{3}})+|\d+)(?:[.,]\d+)?)"
    rf"(?:\s*({_CURR_TOKEN_SIGN_RE}))?"
    rf"(?![A-Za-zÇĞİÖŞÜçğıöşü0-9.,/])",
    flags=re.IGNORECASE,
)


def _canon_currency_code(tok: str) -> str:
    t = _fold_tr(tok).strip(" .,:;()")
    if t in ("tl", "try", "turk lirasi") or tok.strip() == "₺":
        return "TL"
    if t in ("eur", "euro") or tok.strip() == "€":
        return "EUR"
    if t in ("usd", "dolar") or tok.strip() == "$":
        return "USD"
    return ""


def _extract_signed_amount_parts(text: str) -> list[tuple[bool, str, str]]:
    """Metindeki tutarların (negatif_mi, kanonik_mutlak_sayi, kanonik_para_birimi) üçlülerini çıkarır."""
    if not text:
        return []
    cleaned = str(text).replace("\u2212", "-")
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", cleaned)
    cleaned = re.sub(r"\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b", " ", cleaned)
    cleaned = re.sub(
        r"\b[A-Za-zÇĞİÖŞÜçğıöşü0-9]*[A-Za-zÇĞİÖŞÜçğıöşü][A-Za-zÇĞİÖŞÜçğıöşü0-9]*(?:[-_][A-Za-zÇĞİÖŞÜçğıöşü0-9]+)+\b",
        " ",
        cleaned,
    )
    cleaned = re.sub(r"(?<![-−+])\b\d+(?:[.,]\d+)?\s*[-–]\s*\d+(?:[.,]\d+)?\b", " ", cleaned)
    out: list[tuple[bool, str, str]] = []
    for m in _SIGNED_AMT_PARTS_RE.finditer(cleaned):
        pre_s, lead_c, inner_s, num_raw, trail_c = m.groups()
        canon = _canonical_num(num_raw)
        if not canon:
            continue
        is_zero = canon == "0"
        is_neg = (not is_zero) and ("-" in (pre_s or "", inner_s or ""))
        curr = _canon_currency_code(lead_c or trail_c or "")
        out.append((is_neg, canon, curr))
    return out


_TR_MONTH_MAP = {
    "ocak": "01",
    "subat": "02",
    "mart": "03",
    "nisan": "04",
    "mayis": "05",
    "haziran": "06",
    "temmuz": "07",
    "agustos": "08",
    "eylul": "09",
    "ekim": "10",
    "kasim": "11",
    "aralik": "12",
}


def _extract_period_tokens(text: str, *, allow_month_only: bool = False) -> set[str]:
    if not text:
        return set()
    f = _fold_tr(text)
    out: set[str] = set()
    for m in re.finditer(r"\b((?:19|20)\d{2})[-./](0[1-9]|1[0-2])\b", f):
        out.add(f"{m.group(1)}-{m.group(2)}")
    for m in re.finditer(r"\b(0[1-9]|1[0-2])[-./]((?:19|20)\d{2})\b", f):
        out.add(f"{m.group(2)}-{m.group(1)}")
    for m in re.finditer(
        r"\b(ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)\s+((?:19|20)\d{2})\b",
        f,
    ):
        mm = _TR_MONTH_MAP.get(m.group(1))
        if mm:
            out.add(f"{m.group(2)}-{mm}")
    if allow_month_only:
        for m in re.finditer(
            r"\b(ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)\b",
            f,
        ):
            mm = _TR_MONTH_MAP.get(m.group(1))
            if mm and not any(tok.endswith(f"-{mm}") for tok in out):
                out.add(f"m:{mm}")
    return out


_FILENAME_PERIOD_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"(?P<y1>(?:19|20)\d{2})[-_.]?(?P<m1>0[1-9]|1[0-2])(?![0-9])"
    r"|(?P<m2>0[1-9]|1[0-2])[-_.](?P<y2>(?:19|20)\d{2})(?![0-9])"
    r"|(?P<mn>ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)[-_.\s]+(?P<y3>(?:19|20)\d{2})(?![0-9])"
    r")"
)


def resolve_filename_period(file_name: str) -> tuple[str, list[str], bool]:
    """Dosya adından tüm YYYY-MM dönem adaylarını çıkarıp normalize eder; birden fazla farklı ay varsa belirsiz döner."""
    raw = str(file_name or "").strip()
    if not raw:
        return "", [], False
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    stem = re.sub(r"\.[A-Za-z0-9]{1,8}$", "", base)
    folded_stem = _fold_tr(stem)
    unique_months: list[str] = []
    seen_months: set[str] = set()
    for m in _FILENAME_PERIOD_RE.finditer(folded_stem):
        ym = ""
        if m.group("y1") and m.group("m1"):
            ym = f"{m.group('y1')}-{m.group('m1')}"
        elif m.group("m2") and m.group("y2"):
            ym = f"{m.group('y2')}-{m.group('m2')}"
        elif m.group("mn") and m.group("y3"):
            mm = _TR_MONTH_MAP.get(m.group("mn"))
            if mm:
                ym = f"{m.group('y3')}-{mm}"
        if ym and ym not in seen_months:
            seen_months.add(ym)
            unique_months.append(ym)
    if len(unique_months) == 1:
        return unique_months[0], unique_months, False
    if len(unique_months) > 1:
        return "", unique_months, True
    return "", [], False


def _periods_compatible(claim_periods: set[str], entry_periods: set[str]) -> bool:
    if not claim_periods or not entry_periods:
        return False
    if claim_periods & entry_periods:
        return True
    for cp in claim_periods:
        if cp.startswith("m:"):
            mm = cp[2:]
            if any(ep.endswith(f"-{mm}") for ep in entry_periods):
                return True
    for ep in entry_periods:
        if ep.startswith("m:"):
            mm = ep[2:]
            if any(cp.endswith(f"-{mm}") for cp in claim_periods):
                return True
    return False


def _parse_location_metadata(loc_str: str) -> tuple[str, Optional[int], list[str]]:
    s = (loc_str or "").strip()
    if not s:
        return "", None, []
    cells: list[str] = []
    m_cells = re.search(r"\(([^)]+)\)\s*$", s)
    core = s
    if m_cells:
        cells = [
            c.strip().upper()
            for c in m_cells.group(1).split(",")
            if re.fullmatch(r"[A-Za-z]{1,3}\d+|R\d+C\d+", c.strip(), re.IGNORECASE)
        ]
        if cells:
            core = s[: m_cells.start()].strip()
    row_num: Optional[int] = None
    sheet_name = ""
    m_sr = re.match(r"^(?:(.+?)\s*·\s*)?(?:Satır|Satir|Tablo\s+satırı|Tablo\s+satiri)\s+(\d+)$", core, flags=re.IGNORECASE)
    if m_sr:
        sheet_name = (m_sr.group(1) or "").strip()
        row_num = int(m_sr.group(2))
    else:
        sheet_name = core
    return sheet_name, row_num, cells


def _parse_claim_scope_from_text(seg_full: str, *, is_bordro: bool = False) -> dict[str, Any]:
    s = (seg_full or "").strip()
    m_src = re.search(r"#source:doc=(\d+)(?:&ver=(\d+))?", s)
    doc_id = int(m_src.group(1)) if m_src else None
    version_id = int(m_src.group(2)) if (m_src and m_src.group(2)) else None
    sheet_name = ""
    row_num: Optional[int] = None
    cells: list[str] = []
    if m_src:
        after_link = s[m_src.end():]
        m_tail = re.search(r"\)\s*·\s*(.+)$", after_link)
        if m_tail:
            sheet_name, row_num, cells = _parse_location_metadata(m_tail.group(1))

    before_src = re.split(r"\s+—\s+|\[[^]]+]\(#source:", s, maxsplit=1)[0].strip()
    periods: set[str] = set()
    m_paren = re.search(r"\(([^)]+)\)\s*$", before_src)
    if m_paren:
        for part in m_paren.group(1).split("·"):
            pf = _fold_tr(part).strip()
            if not pf or "belirsiz" in pf:
                continue
            periods.update(_extract_period_tokens(part, allow_month_only=True))
    if not periods and not is_bordro:
        periods.update(_extract_period_tokens(before_src, allow_month_only=False))
    elif not periods and is_bordro:
        periods.update(_extract_period_tokens(before_src, allow_month_only=False))

    return {
        "doc_id": doc_id,
        "version_id": version_id,
        "sheet_name": sheet_name,
        "row_num": row_num,
        "cells": cells,
        "periods": periods,
    }


def _entry_scope_fields(entry: dict[str, Any]) -> tuple[str, Optional[int], list[str], set[str]]:
    loc_str = str(entry.get("location_label") or entry.get("section_title") or "").strip()
    sh, rn, cells = _parse_location_metadata(loc_str)
    if entry.get("sheet_name"):
        sh = str(entry["sheet_name"]).strip()
    if entry.get("row_index") is not None and rn is None:
        try:
            rn = int(entry["row_index"])
        except (TypeError, ValueError):
            pass
    explicit_cells: list[str] = []
    for c in (entry.get("evidence_cells") or []):
        cs = str(c or "").strip().upper()
        if cs and cs not in explicit_cells:
            explicit_cells.append(cs)
    if entry.get("cell_address"):
        ca = str(entry["cell_address"]).strip().upper()
        if ca and ca not in explicit_cells:
            explicit_cells.insert(0, ca)
    eff_cells = explicit_cells or cells

    raw_txt = "\n".join(
        str(x)
        for x in (
            entry.get("text") or entry.get("content") or entry.get("snippet") or "",
            entry.get("excerpt") or "",
        )
        if x
    )
    periods: set[str] = set()
    if entry.get("period"):
        periods.update(_extract_period_tokens(str(entry["period"]), allow_month_only=True))
    # Satırdaki Dönem alanından veya metinden dönem bilgisi çıkar
    for seg in raw_txt.split("|"):
        if re.search(r"\b(?:d[öo]nem|ay|period|bordro\s*ay[ıi])\b", _fold_tr(seg)):
            periods.update(_extract_period_tokens(seg, allow_month_only=True))
    periods.update(_extract_period_tokens(raw_txt, allow_month_only=False))
    if not periods:
        # Hücreye/metne yazılmış açık dönem önceliklidir; yalnız açık dönem yoksa tek-aylı dosya adı dönemine düş
        dp_raw = str(entry.get("doc_period") or "").strip()
        if dp_raw:
            dp_single, _, dp_ambig = resolve_filename_period(dp_raw)
            if dp_single and not dp_ambig:
                periods.add(dp_single)
        elif entry.get("file_name"):
            fn_single, _, fn_ambig = resolve_filename_period(str(entry["file_name"]))
            if fn_single and not fn_ambig:
                periods.add(fn_single)
    return sh, rn, eff_cells, periods


def _filter_entries_by_claim_scope(
    evidence_entries: Sequence[dict[str, Any]],
    scope: dict[str, Any],
    *,
    person_name: str = "",
    strict_bordro: bool = False,
) -> tuple[list[dict[str, Any]], Optional[str]]:
    pool = [
        e for e in evidence_entries
        if not person_name or not e.get("person_name") or _text_mentions_person(person_name, str(e.get("person_name")))
    ]
    if not pool:
        return [], None

    doc_id = scope.get("doc_id")
    if doc_id is not None and any(e.get("doc_id") is not None for e in pool):
        d_pool = [e for e in pool if e.get("doc_id") is not None and int(e["doc_id"]) == int(doc_id)]
        if strict_bordro and not d_pool:
            return [], f"atıf yaptığı belge (doc={doc_id}) ile eşleşmedi."
        if d_pool:
            pool = d_pool

    ver_id = scope.get("version_id")
    if ver_id is not None and any(e.get("version_id") is not None for e in pool):
        v_pool = [e for e in pool if e.get("version_id") is not None and int(e["version_id"]) == int(ver_id)]
        if strict_bordro and not v_pool:
            return [], f"atıf yaptığı belge sürümü (v{ver_id}) ile eşleşmedi."
        if v_pool:
            pool = v_pool

    parsed_pool = [(e, _entry_scope_fields(e)) for e in pool]

    sh_name = str(scope.get("sheet_name") or "").strip()
    if sh_name and any(sh for _, (sh, _, _, _) in parsed_pool):
        sh_f = _fold_tr(sh_name)
        sh_pool = [(e, meta) for e, meta in parsed_pool if meta[0] and _fold_tr(meta[0]) == sh_f]
        if strict_bordro and not sh_pool:
            return [], f"atıf yaptığı sayfa ({sh_name}) ile eşleşmedi."
        if sh_pool:
            parsed_pool = sh_pool

    cited_cells = list(scope.get("cells") or [])
    if cited_cells and any(cells for _, (_, _, cells, _) in parsed_pool):
        fee_cell = cited_cells[0]
        cited_set = set(cited_cells)
        c_pool = [
            (e, meta) for e, meta in parsed_pool
            if meta[2] and (fee_cell in meta[2] or bool(cited_set & set(meta[2])))
        ]
        if strict_bordro and not c_pool:
            return [], f"atıf yaptığı hücre ({', '.join(cited_cells)}) ile eşleşmedi."
        if c_pool:
            parsed_pool = c_pool
    elif scope.get("row_num") is not None and any(rn is not None for _, (_, rn, _, _) in parsed_pool):
        rn_target = int(scope["row_num"])
        r_pool = [(e, meta) for e, meta in parsed_pool if meta[1] == rn_target]
        if strict_bordro and not r_pool:
            return [], f"atıf yaptığı satır (Satır {rn_target}) ile eşleşmedi."
        if r_pool:
            parsed_pool = r_pool

    raw_periods = scope.get("periods")
    claim_periods: set[str] = {str(p) for p in raw_periods} if isinstance(raw_periods, (list, tuple, set, frozenset)) else set()
    if claim_periods and any(pers for _, (_, _, _, pers) in parsed_pool):
        p_pool = [(e, meta) for e, meta in parsed_pool if _periods_compatible(claim_periods, meta[3])]
        if strict_bordro and not p_pool:
            return [], "atıf yaptığı dönem kaynak kanıtıyla eşleşmedi."
        if p_pool:
            parsed_pool = p_pool

    return [e for e, _ in parsed_pool], None


def detect_sign_inversions(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    calculations: Optional[Sequence[dict[str, Any]]] = None,
) -> list[str]:
    """Yanıttaki para/bordro tutarlarının kaynaktaki eksi/artı işaretini kendi kaynak bağlamında koruyup korumadığını denetler."""
    if not answer or not evidence_entries:
        return []

    def _collect_signs(entries: Sequence[dict[str, Any]]) -> dict[str, set[bool]]:
        signs: dict[str, set[bool]] = {}
        for ent in entries:
            if ent.get("is_delegated_summary"):
                continue
            txt = "\n".join(
                str(x)
                for x in (
                    ent.get("text") or ent.get("content") or ent.get("snippet") or "",
                    ent.get("excerpt") or "",
                )
                if x
            )
            for is_neg, canon, _ in _extract_signed_amount_parts(txt):
                if canon != "0":
                    signs.setdefault(canon, set()).add(is_neg)
        return signs

    global_signs = _collect_signs(evidence_entries)
    if not global_signs:
        return []

    calc_nums: set[str] = set()
    for tok in _calculation_allowed_tokens(calculations):
        c = _canonical_num(tok)
        if c:
            calc_nums.add(c)

    errs: list[str] = []
    seen: set[str] = set()
    cur_person = ""
    for ln in answer.splitlines():
        ls = ln.strip()
        if not ls:
            continue
        m_hdr = re.match(r"^#{2,4}\s*(?:\d+\.\s*)?([^\n]+)$", ls)
        if m_hdr:
            cur_person = m_hdr.group(1).strip()
            continue

        # Liste madde işaretini temizle ki '- 1000.5 TL' madde imiyle eksi işareti karışmasın
        ls_no_bullet = re.sub(r"^(?:[-*•]\s+|#{1,6}\s+|\d+[.)]\s+)", "", ls)
        ls_f_head = _fold_tr(ls_no_bullet)
        if any(
            ls_f_head.startswith(skip)
            for skip in (
                "durum:", "dogrulama reddi:", "butce notu:", "aidiyet uyarisi:",
                "bilgi:", "hata:", "kapsam:", "arastirma izi:", "verilen ipucu",
            )
        ):
            continue

        has_line_payroll_ctx = any(
            k in ls_f_head for k in ("bordro", "ucret", "maas", "tutar", "net", "brut", "kesinti", "odeme")
        )
        segs = [sg.strip() for sg in ls_no_bullet.split("|") if sg.strip()] if "|" in ls_no_bullet else [ls_no_bullet]
        for seg in segs:
            scope = _parse_claim_scope_from_text(seg, is_bordro=has_line_payroll_ctx)
            seg_no_src = re.sub(r"\s+—\s+\[[^]]+]\(#source:[^)]+\)(?:\s*·\s*[^|]+)?", "", seg)
            seg_no_src = re.sub(r"\[\s*\d+(?:\s*[-,–]\s*\d+)*\s*]", "", seg_no_src)
            seg_f = _fold_tr(seg_no_src)
            has_payroll_ctx = has_line_payroll_ctx or any(
                k in seg_f for k in ("bordro", "ucret", "maas", "tutar", "net", "brut", "kesinti", "odeme")
            )
            amts = _extract_signed_amount_parts(seg_no_src)
            if not amts:
                continue

            scoped_entries, scope_err = _filter_entries_by_claim_scope(
                evidence_entries,
                scope,
                person_name=cur_person,
                strict_bordro=has_payroll_ctx,
            )
            if scope_err:
                if scope_err not in seen:
                    seen.add(scope_err)
                    errs.append(f"Bordro tutarı doğrulanamadı ({scope_err})")
                continue
            ev_signs = _collect_signs(scoped_entries) if scoped_entries else global_signs

            for is_neg, canon, curr in amts:
                if not curr and not has_payroll_ctx:
                    continue
                if canon in calc_nums:
                    continue
                allowed_signs = ev_signs.get(canon)
                if allowed_signs and is_neg not in allowed_signs:
                    if is_neg:
                        msg = f"Yanıtta '{canon}' tutarı eksi işaretli verilmiş ancak kaynakta negatif desteklenmiyor."
                    else:
                        msg = f"Kaynaktaki negatif '{canon}' tutarının eksi işareti yanıtta korunmamış."
                    if msg not in seen:
                        seen.add(msg)
                        errs.append(msg)
    return errs


_QUESTION_STOPWORDS = {
    "nedir", "nelerdir", "kactir", "kac", "hangi", "nerede", "nereye", "nereden",
    "nasil", "ne", "mi", "midir", "mudur", "musunuz", "misiniz", "misin", "var",
    "yok", "hakkinda", "bilgi", "bilgisi", "genel", "bana", "lutfen", "acaba",
    "bir", "bu", "su", "o", "ve", "veya", "ile", "icin", "olan", "olarak",
    "daha", "cok", "az", "en", "gibi", "kadar", "sonra", "once", "ama", "ancak",
    "ki", "de", "da", "yaz", "soyle", "acikla", "listele", "bul", "ara",
    "kontrol", "et", "eder", "misin", "mudur", "midir", "midi",
}


def _content_tokens(text: str) -> set[str]:
    norm = _normalize_for_match(text)
    stop = set(_ENTITY_STOPWORDS) | set(_POLARITY_STOPWORDS) | set(_QUESTION_STOPWORDS)
    return {t for t in re.findall(r"[a-z0-9]+", norm) if len(t) >= 3 and t not in stop}


def _tokens_overlap(left: set[str], right: set[str]) -> set[str]:
    """Tam eşleşme veya 4 karakterlik Türkçe kök önekiyle alan sözcüklerini eşleştirir."""
    matched: set[str] = set()
    for a in left:
        for b in right:
            if a == b or (len(a) >= 4 and len(b) >= 4 and a[:4] == b[:4]):
                matched.add(a if len(a) <= len(b) else b)
    return matched


# Yalnızca bu tür ortak adlar üzerinden eşleşmek, farklı hedefleri birbirine karıştırır.
_GENERIC_OVERLAP_TOKENS = {
    "muzesi", "muze", "camii", "cami", "parki", "park", "binasi", "bina", "merkezi",
    "merkez", "ilcesi", "ilce", "koyu", "koy", "mahallesi", "mahalle", "sokagi",
    "sokak", "caddesi", "cadde", "bolgesi", "bolge", "sahasi", "saha", "raporu",
    "rapor", "dosyasi", "dosya", "belgesi", "belge", "kaydi", "kayit", "degeri",
    "deger", "tarihi", "tarih", "yili", "yil", "acilisi", "acilis", "kurulusu",
    "kurulus", "bilgisi", "bilgi", "sonucu", "sonuc", "notu", "not",
}


_EMAIL_HEADER_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*{1,2})?"
    r"(?:"
    r"(?:Gönderen|Gonderen|Gönderildi|Gonderildi|Kime|Bilgi|Konu|Kimden|From|Sent|To|Cc|Bcc|Subject)\s*:"
    r"|(?:Özet|Ozet|Summary)\s*:.*?(?:(?<![A-Za-zÇĞİÖŞÜçğıöşü0-9_])(?:Gönderen|Gonderen|Gönderildi|Gonderildi|Kimden|From|Sent)\s*:|(?:Kime|To)\s*:.*?(?:Konu|Subject)\s*:)"
    r"|.*?(?<![A-Za-zÇĞİÖŞÜçğıöşü0-9_])(?:Gönderen|Gonderen|Kimden|From)\s*:.*?(?<![A-Za-zÇĞİÖŞÜçğıöşü0-9_])(?:Gönderildi|Gonderildi|Sent|Kime|To|Konu|Subject)\s*:"
    r"|.*?(?<![A-Za-zÇĞİÖŞÜçğıöşü0-9_])(?:Gönderildi|Gonderildi|Sent)\s*:.*?(?<![A-Za-zÇĞİÖŞÜçğıöşü0-9_])(?:Kime|To|Konu|Subject)\s*:"
    r")",
    re.IGNORECASE,
)
_BRACKET_META_PREFIX_RE = re.compile(
    r"^\s*(?:\[(?:Bölüm|Bolum|Çalışma Sayfası|Calisma Sayfasi|Tablo Sütunları|Tablo Sutunlari)\s*:[^\]]*\]\s*)+",
    re.IGNORECASE,
)
_MONETARY_METRIC_CUES = (
    "tl", "try", "usd", "eur", "lira", "tutar", "bedel", "toplam", "fatura",
    "hakedis", "odeme", "odenecek", "matrah", "kdv", "fiyat", "ucret",
    "maas", "bordro", "teklif", "maliyet", "gider",
)
_ADDRESS_META_LINE_RE = re.compile(
    r"\b(?:mahallesi|mah\.|sokak|sok\.|sk\.|cadde|cad\.|bulvar|ada|parsel|pafta|"
    r"vergi\s+dairesi|vkn|tckn|mersis|ticaret\s+sicil|iban|pbx|faks|fax|tel|"
    r"envanter(?:\s+giris)?\s+tarihi|duzenlenme\s+tarihi)\b",
    re.IGNORECASE,
)
_CURRENCY_OR_UNIT_NUMBER_RE = re.compile(
    r"(?<!\w)\d+(?:[.,]\d+)*\s*(?:tl|try|usd|eur|₺|\$|€|%|kg|gr|g|m|cm|mm|m2|m3|lt|litre|gun|gün|ay|yil|yıl|adet|porsiyon|saat)\b"
    r"|(?:₺|\$|€)\s*\d+(?:[.,]\d+)*\b",
    re.IGNORECASE,
)
_MONETARY_SEG_NUMBER_RE = re.compile(
    r"(?<!\w)\d+(?:[.,]\d+)*\s*(?:tl|try|usd|eur|₺|\$|€|lira)\b|(?:₺|\$|€)\s*\d+(?:[.,]\d+)*\b",
    re.IGNORECASE,
)
_FORMATTED_AMOUNT_RE = re.compile(r"(?<!\w)\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?(?!\w)|(?<!\w)\d+[.,]\d{2}(?!\w)")


def _split_evidence_line_sentences(line: str) -> list[str]:
    """Satırları cümlelere bölerken 1.2. gibi bölüm numaralarından ve kısaltmalardan bölme yapmaz."""
    parts: list[str] = []
    start = 0
    for m in re.finditer(r"[.!?](?:\s+|$)", line):
        end_punct = m.start()
        prefix = line[start : end_punct + 1]
        if re.search(r"(?:^|[\s>·:])\d+(?:\.\d+)*\.$", prefix) and not re.search(r"=\s*\d+\.$", prefix):
            continue
        if re.search(r"\b(?:T\.C|No|Dr|Av|Prof|vb|vs|Mah|Sok|Sk|Cad|Bkz|S|Md)\.$", prefix, re.IGNORECASE):
            continue
        seg = line[start : end_punct + 1].strip()
        if seg:
            parts.append(seg)
        start = m.end()
    tail = line[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def detect_contradicted_missing_info_claims(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    question: str = "",
) -> list[str]:
    """Yanıt bir alan için 'kayıt yok' derken kanıt aynı alanda sayısal değer içeriyorsa çelişkiyi bildirir.

    Yalnızca aynı kanıt tümcesinde sorulan alan sözcüğü ve sayı birlikte geçerse çelişki sayılır.
    Böylece envanter tarihi gibi meta sayılar, açılış yılı yokluğu iddiasını yanlışlıkla çelişkili göstermez.
    """
    if not answer or not evidence_entries or not question:
        return []

    filtered_evidence = [
        ev for ev in evidence_entries
        if isinstance(ev, dict) and not _is_citation_or_evidence_domain_mismatched(ev, question=question)
    ]
    if not filtered_evidence:
        return []

    q_tokens = _content_tokens(question)
    if not q_tokens:
        return []
    q_norm = _normalize_for_match(question)
    q_org_phrases = _extract_multiword_org_phrases(question)

    pos_ans_nums: set[str] = set()
    pos_ans_parts: list[str] = []
    for raw_s in re.split(r"(?<=[.!?])\s+|\n+|;\s*", answer):
        s_clean = raw_s.strip()
        if s_clean and not _sentence_indicates_missing_info(_normalize_for_match(s_clean)):
            pos_ans_nums.update(_extract_significant_numbers(s_clean))
            pos_ans_parts.append(s_clean)
    pos_ans_norm = _normalize_for_match(" ".join(pos_ans_parts))
    pos_ans_tokens_all = set(re.findall(r"[a-z0-9]+", pos_ans_norm)) if pos_ans_norm else set()

    out: list[str] = []
    seen: set[str] = set()
    for raw_sent in re.split(r"(?<=[.!?])\s+|\n+|;\s*", answer):
        sent = raw_sent.strip()
        if not sent:
            continue
        sent_norm = _normalize_for_match(sent)
        if not _sentence_indicates_missing_info(sent_norm):
            continue
        is_no_additional_disclaimer = any(
            k in sent_norm
            for k in ("baska", "haricinde", "disinda", "ek olarak", "ilave", "diger bir")
        )
        asked = _tokens_overlap(q_tokens, _content_tokens(sent))
        if not asked:
            continue

        sent_org_phrases = _extract_multiword_org_phrases(sent)
        req_org_phrases = sent_org_phrases or q_org_phrases
        q_and_sent_norm = f"{q_norm} {sent_norm}"
        is_monetary_query = any(c in q_and_sent_norm for c in _MONETARY_METRIC_CUES)

        found_for_sent = False
        for ev in filtered_evidence:
            ev_text = str(ev.get("text") or ev.get("content") or ev.get("snippet") or "")
            if not ev_text:
                continue
            ev_fname = str(ev.get("file_name") or "")
            ev_fname_norm = _normalize_for_match(ev_fname)
            ev_name_tokens = _content_tokens(ev_fname)
            ev_stem_norm = _normalize_for_match(Path(ev_fname).stem) if ev_fname else ""
            if req_org_phrases:
                ev_blob = _fold_tr(
                    f"{ev_fname} {ev.get('file_path') or ''} {ev.get('section_title') or ''} {ev_text}"
                )
                if not any(_text_matches_org_phrase(ev_blob, phr) for phr in req_org_phrases):
                    continue
            ev_id_tokens = {
                t for t in re.findall(r"[a-z0-9]+", ev_fname_norm)
                if len(t) >= 5 and any(ch.isdigit() for ch in t)
            }
            ev_already_mentioned_in_pos = bool(
                pos_ans_norm
                and (
                    (ev_stem_norm and len(ev_stem_norm) >= 4 and ev_stem_norm in pos_ans_norm)
                    or (ev_id_tokens and bool(ev_id_tokens & pos_ans_tokens_all))
                )
            )
            for raw_line in re.split(r"[\n\r;]+", ev_text):
                line = _BRACKET_META_PREFIX_RE.sub("", raw_line.strip()).strip()
                if not line or _EMAIL_HEADER_LINE_RE.match(line):
                    continue
                for seg in _split_evidence_line_sentences(line):
                    seg = seg.strip()
                    if not seg:
                        continue
                    seg_norm = _normalize_for_match(seg)
                    if _sentence_indicates_missing_info(seg_norm):
                        continue
                    if any(c in seg_norm for c in _COMMERCE_NOISE_CUES):
                        continue
                    if _METADATA_DATE_LINE_RE.search(seg_norm):
                        continue
                    has_unit_or_curr = bool(_CURRENCY_OR_UNIT_NUMBER_RE.search(seg))
                    has_fin_cue = any(
                        c in seg_norm
                        for c in ("odenecek", "tutar", "bedel", "matrah", "kdv", "toplam", "fiyat", "maas", "ucret")
                    )
                    if _ADDRESS_META_LINE_RE.search(seg_norm) and not has_unit_or_curr and not has_fin_cue:
                        continue
                    matched = _tokens_overlap(asked, _content_tokens(seg))
                    matched = {
                        m for m in matched
                        if m not in _GENERIC_OVERLAP_TOKENS and m not in ev_name_tokens
                    }
                    if not matched:
                        continue
                    seg_nums = set(_extract_significant_numbers(seg))
                    if not seg_nums:
                        continue
                    if is_no_additional_disclaimer and pos_ans_parts:
                        if (pos_ans_nums and (seg_nums & pos_ans_nums)) or ev_already_mentioned_in_pos:
                            continue
                        if is_monetary_query:
                            has_monetary_val = bool(_MONETARY_SEG_NUMBER_RE.search(seg)) or (
                                has_fin_cue and bool(_FORMATTED_AMOUNT_RE.search(seg))
                            )
                            if not has_monetary_val:
                                continue
                        elif not has_unit_or_curr and _is_empty_header_or_address_chunk(seg):
                            continue
                    label = ", ".join(sorted(matched)[:3])
                    msg = (
                        f"Yanıt '{label}' için kayıt bulunamadığını belirtiyor; "
                        f"ancak kaynakta aynı alanda sayısal değer var: '{seg[:180]}'."
                    )
                    if msg not in seen:
                        seen.add(msg)
                        out.append(msg)
                    found_for_sent = True
                    break
                if found_for_sent:
                    break
            if found_for_sent:
                break
    return out


_ABSOLUTE_ABSENCE_RE = re.compile(
    r"\b(?:bulunmamaktad[ıi]r|yer\s+almamaktad[ıi]r|yoktur|mevcut\s+de[ğg]ildir|"
    r"bulunamad[ıi]|tespit\s+edilemedi|rastlanmad[ıi]|hi[çc]bir\s+kay[ıi]t|"
    r"kayd[ıi]\s+(?:yok|bulunamad[ıi]|bulunmamaktad[ıi]r))\b",
    re.IGNORECASE,
)


def _has_unqualified_absolute_absence_claim(answer: str) -> bool:
    """Kapsam/tarama sınırı varken mutlak yokluk bildiren ifadeleri tespit eder."""
    body = _strip_markdown_sources_footer(answer or "")
    if not body:
        return False
    for raw_sent in re.split(r"(?<=[.!?\n])\s+|\n+", body):
        s_clean = raw_sent.strip()
        if not s_clean:
            continue
        s_norm = _fold_tr(s_clean)
        if _ABSOLUTE_ABSENCE_RE.search(s_norm):
            # Yalnızca taranan kapsamı açıkça sınırlayan ifadeler muaf olabilir
            if any(
                k in s_norm
                for k in (
                    "incelenen belgeler",
                    "incelenen kesitler",
                    "incelenen dosyalar",
                    "taranan belgeler",
                    "taranan kapsam",
                    "taranan dosyalar",
                    "okunan belgeler",
                    "bu dosyalarda",
                    "bu belgelerde",
                    "bu kesitlerde",
                )
            ):
                continue
            return True
    return False


_ARITH_UNIT_WORDS_RE = re.compile(
    r"^(?:TL|TRY|USD|EUR|GBP|CHF|gün|gun|ay|yıl|yil|saat|adet|kişi|kisi|kg|gr|kPa|MPa|m2|m3|m|₺|\$|€)$",
    re.IGNORECASE,
)
_ARITH_ORDINAL_PREFIX_RE = re.compile(
    r"\b\d{1,2}\.\s*(?:dilim(?:de|i|in|e)?|kademe(?:de|si)?|basamak|sat[ıi]r|madde)\b",
    re.IGNORECASE,
)
_ARITH_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(\(|\))"
    r"|([+\-−–×÷*/·])"
    r"|(%\s*\d+(?:[.,]\d+)*|\d+(?:[.,]\d+)*(?:\s*%)?)"
    r"|([A-Za-zÇĞİÖŞÜçğıöşü₺$€²³]+)"
    r")"
)


def _parse_arith_decimal(token: str) -> tuple[Optional[Decimal], bool]:
    """Aritmetik denklem içindeki Türkçe/uluslararası sayıyı veya yüzdeyi Decimal'e çevirir."""
    raw = str(token or "").strip()
    if not raw:
        return None, False
    is_pct = "%" in raw
    cleaned = raw.replace("%", "").strip()
    if not cleaned:
        return None, is_pct
    if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", cleaned):
        cleaned = cleaned.replace(".", "")
    elif re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", cleaned):
        cleaned = cleaned.replace(",", "")
    elif "." in cleaned and "," in cleaned:
        dec_mark = "." if cleaned.rfind(".") > cleaned.rfind(",") else ","
        grp_mark = "," if dec_mark == "." else "."
        cleaned = cleaned.replace(grp_mark, "").replace(dec_mark, ".")
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None, is_pct
    if is_pct:
        return dec / Decimal("100"), True
    return dec, False


def _tokenize_arith_span(span: str, *, from_right: bool) -> Optional[list[tuple[str, Any, bool]]]:
    """Bir eşittir/yaklaşık işaretinin sol veya sağ tarafındaki bitişik aritmetik tokenlarını ayrıştırır."""
    text = span
    tokens: list[tuple[str, Any, bool]] = []
    if not from_right:
        pos = 0
        n = len(text)
        while pos < n:
            if text[pos].isspace():
                pos += 1
                continue
            m = _ARITH_TOKEN_RE.match(text, pos)
            if not m:
                break
            paren, op, num, word = m.groups()
            pos = m.end()
            if word is not None:
                if _ARITH_UNIT_WORDS_RE.match(word):
                    continue
                break
            if paren is not None:
                if (
                    paren == "("
                    and tokens
                    and (
                        tokens[-1][0] == "NUM"
                        or (tokens[-1][0] == "PAREN" and tokens[-1][1] == ")")
                    )
                ):
                    break
                tokens.append(("PAREN", paren, False))
            elif op is not None:
                norm_op = "*" if op in {"×", "·"} else ("/" if op == "÷" else ("-" if op in {"−", "–"} else op))
                tokens.append(("OP", norm_op, False))
            elif num is not None:
                dec, is_pct = _parse_arith_decimal(num)
                if dec is None:
                    break
                tokens.append(("NUM", dec, is_pct))
        return tokens

    # Sol taraf için tüm geçerli token dizilerini tarayıp `=` öncesi kesintisiz soneki seç
    all_runs: list[list[tuple[str, Any, bool]]] = []
    cur_run: list[tuple[str, Any, bool]] = []
    pos = 0
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch.isspace():
            pos += 1
            continue
        m = _ARITH_TOKEN_RE.match(text, pos)
        if not m:
            if cur_run:
                cur_run = []
            pos += 1
            continue
        paren, op, num, word = m.groups()
        pos = m.end()
        if word is not None:
            if _ARITH_UNIT_WORDS_RE.match(word):
                continue
            cur_run = []
            continue
        if paren is not None:
            cur_run.append(("PAREN", paren, False))
        elif op is not None:
            norm_op = "*" if op in {"×", "·"} else ("/" if op == "÷" else ("-" if op in {"−", "–"} else op))
            cur_run.append(("OP", norm_op, False))
        elif num is not None:
            dec, is_pct = _parse_arith_decimal(num)
            if dec is None:
                cur_run = []
                continue
            cur_run.append(("NUM", dec, is_pct))
        all_runs.append(list(cur_run))

    # Yalnızca doğrudan `=` öncesine kadar devam eden son token dizisini döndür
    tail = text.rstrip()
    if not tail or not cur_run:
        return None
    # Son karakterin `)` / sayı / yüzde / izin verilen birim olması gerekir
    last_m = re.search(r"(\S+)\s*$", tail)
    if not last_m:
        return None
    last_tok = last_m.group(1)
    if not (
        last_tok.endswith(")")
        or re.search(r"\d%?$|\d$", last_tok)
        or _ARITH_UNIT_WORDS_RE.match(last_tok)
    ):
        return None
    return cur_run


def _eval_arith_tokens(tokens: Sequence[tuple[str, Any, bool]]) -> Optional[Decimal]:
    """Güvenli özyinelemeli inişli (recursive-descent) Decimal aritmetik değerlendirici."""
    if not tokens:
        return None
    idx = 0
    n = len(tokens)

    def _parse_expr() -> Optional[Decimal]:
        nonlocal idx
        val = _parse_term()
        if val is None:
            return None
        while idx < n and tokens[idx][0] == "OP" and tokens[idx][1] in {"+", "-"}:
            op = tokens[idx][1]
            idx += 1
            rhs = _parse_term()
            if rhs is None:
                return None
            val = (val + rhs) if op == "+" else (val - rhs)
        return val

    def _parse_term() -> Optional[Decimal]:
        nonlocal idx
        val = _parse_factor()
        if val is None:
            return None
        while idx < n and tokens[idx][0] == "OP" and tokens[idx][1] in {"*", "/"}:
            op = tokens[idx][1]
            idx += 1
            rhs = _parse_factor()
            if rhs is None:
                return None
            if op == "*":
                val = val * rhs
            else:
                if rhs == Decimal("0"):
                    return None
                val = val / rhs
        return val

    def _parse_factor() -> Optional[Decimal]:
        nonlocal idx
        if idx >= n:
            return None
        kind, val, _ = tokens[idx]
        if kind == "OP" and val in {"+", "-"}:
            idx += 1
            inner = _parse_factor()
            if inner is None:
                return None
            return -inner if val == "-" else inner
        if kind == "NUM":
            idx += 1
            return val
        if kind == "PAREN" and val == "(":
            idx += 1
            inner = _parse_expr()
            if inner is None or idx >= n or tokens[idx][0] != "PAREN" or tokens[idx][1] != ")":
                return None
            idx += 1
            return inner
        return None

    res = _parse_expr()
    if res is None or idx != n:
        return None
    return res


def detect_arithmetic_contradictions(
    answer: str,
    tolerance: Decimal = Decimal("0.02"),
) -> list[str]:
    """Yanıt metnindeki açık dört işlem ve yüzde denklemlerini (`=`, `≈`) Decimal ile denetler."""
    if not answer or not answer.strip():
        return []

    cleaned_body = _strip_markdown_sources_footer(answer)
    errors: list[str] = []
    seen: set[str] = set()

    for raw_line in cleaned_body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # LaTeX matematik ve sarmalayıcılarını `=`/`≈` kontrolünden önce normalleştir
        line = re.sub(r"\\(?:approx|simeq)\b", " ≈ ", line)
        line = re.sub(r"\\(?:times|cdot)\b", " × ", line)
        line = re.sub(r"\\div\b", " ÷ ", line)
        line = line.replace(r"\%", "%").replace("{,}", ",").replace("{.}", ".")
        for _ in range(3):
            line = re.sub(
                r"\\(?:text|mathbf|mathrm|textbf|mathit|operatorname)\s*\{([^{}]*)\}",
                r" \1 ",
                line,
            )
        line = re.sub(r"\\(?:left|right)\s*([()\[\]])", r"\1", line)
        line = re.sub(r"\\frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"(\1 ÷ \2)", line)
        line = line.replace(r"\\", "; ")
        line = re.sub(r"\\[,;!]", " ", line)
        line = line.replace("$$", " ").replace("$", " ")
        if "=" not in line and "≈" not in line:
            continue
        if re.fullmatch(r"[\s|:-]+", line):
            continue
        # Başlık/madde numarası ve Markdown biçimleme ayraçlarını temizle
        line = re.sub(r"^(?:[-*•]\s+|#{1,6}\s+|\d+[.)]\s+)", "", line)
        line = line.replace("**", " ").replace("__", " ").replace("`", " ")
        line = _ARITH_ORDINAL_PREFIX_RE.sub(" ", line)
        # Tarihleri, atıf indekslerini ve markdown link hedeflerini maskele
        line = re.sub(r"\]\([^)]+\)", "] ", line)
        line = re.sub(r"\[\s*\d+(?:\s*[-,–]\s*\d+)*\s*\]", " ", line)
        line = re.sub(r"\b\d{1,2}[./]\d{1,2}[./]\d{4}\b", " ", line)
        line = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", line)

        eq_matches = list(re.finditer(r"[=≈]", line))
        if not eq_matches:
            continue

        for m_idx, eq_m in enumerate(eq_matches):
            eq_pos = eq_m.start()
            eq_sym = eq_m.group(0)
            left_bound = eq_matches[m_idx - 1].end() if m_idx > 0 else 0
            right_bound = eq_matches[m_idx + 1].start() if m_idx + 1 < len(eq_matches) else len(line)

            left_raw = line[left_bound:eq_pos]
            right_raw = line[eq_pos + 1 : right_bound]
            # Tablo hücresi veya noktalı virgül sınırını aşma
            if "|" in left_raw:
                left_raw = left_raw.rsplit("|", 1)[-1]
            if ";" in left_raw:
                left_raw = left_raw.rsplit(";", 1)[-1]
            if "|" in right_raw:
                right_raw = right_raw.split("|", 1)[0]
            if ";" in right_raw:
                right_raw = right_raw.split(";", 1)[0]

            # Dönem (2026/01) veya yıl aralığı (2025-2026) ifadelerini yanlış pozitiften koru
            if re.fullmatch(r"\s*(?:19|20)\d{2}\s*/\s*(?:0[1-9]|1[0-2])\s*", left_raw):
                continue
            if re.fullmatch(r"\s*(?:19|20)\d{2}\s*[-–]\s*(?:19|20)\d{2}\s*", left_raw):
                continue

            lhs_tokens = _tokenize_arith_span(left_raw, from_right=True)
            rhs_tokens = _tokenize_arith_span(right_raw, from_right=False)
            if not lhs_tokens or not rhs_tokens:
                continue

            # Parantez içindeki denklemlerde (`(a + b ≈ c)`) kalan eşleşmemiş dış parantezleri temizle
            while lhs_tokens and lhs_tokens[0][0] == "PAREN" and lhs_tokens[0][1] == "(":
                depth = 0
                closed = False
                for tok in lhs_tokens:
                    if tok[0] == "PAREN":
                        depth += 1 if tok[1] == "(" else -1
                        if depth == 0:
                            closed = True
                            break
                if closed:
                    break
                lhs_tokens.pop(0)
            while rhs_tokens and rhs_tokens[-1][0] == "PAREN" and rhs_tokens[-1][1] == "(":
                rhs_tokens.pop()
            while rhs_tokens and rhs_tokens[-1][0] == "PAREN" and rhs_tokens[-1][1] == ")":
                depth = 0
                opened = False
                for tok in reversed(rhs_tokens):
                    if tok[0] == "PAREN":
                        depth += 1 if tok[1] == ")" else -1
                        if depth == 0:
                            opened = True
                            break
                if opened:
                    break
                rhs_tokens.pop()
            if not lhs_tokens or not rhs_tokens:
                continue

            # En az bir ikili işlem operatörü içermeyen (ör. yalnızca tek sayı içeren) sol tarafları atla
            has_binary_op = any(
                lhs_tokens[i][0] == "OP"
                and i > 0
                and lhs_tokens[i - 1][0] in {"NUM", "PAREN"}
                for i in range(len(lhs_tokens))
            )
            if not has_binary_op:
                continue

            lhs_val = _eval_arith_tokens(lhs_tokens)
            rhs_val = _eval_arith_tokens(rhs_tokens)
            if lhs_val is None or rhs_val is None:
                continue

            rhs_is_pct_only = (len(rhs_tokens) == 1 and rhs_tokens[0][2] is True)
            eff_tol = Decimal("0.0002") if rhs_is_pct_only else tolerance
            diff = abs(lhs_val - rhs_val)
            if diff > eff_tol:
                calc_str = f"{lhs_val.quantize(Decimal('0.01'))}"
                rhs_str = right_raw.strip().splitlines()[0][:60].strip()
                lhs_str = left_raw.strip().splitlines()[-1][-80:].strip()
                msg = (
                    f"Aritmetik çelişki: '{lhs_str} {eq_sym} {rhs_str}' ifadesinde "
                    f"hesaplanan değer {calc_str} iken farklı sonuç yazılmıştır (fark: {diff.quantize(Decimal('0.01'))})."
                )
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)

    return errors


_DISCOUNT_RECEIPT_STOPAJ_NEG_RE = re.compile(
    r"\b(?:"
    r"(?:stopaj|tevkifat)\w*(?:\s*(?:\([^)]+\)|veya|ya\s+da|kesinti\w*|tutar\w*|vergi\w*|iade\w*)){0,4}\s+"
    r"(?:yok\w*|bulunmam\w*|icermem\w*|icermez\w*|degil\w*|olmadig\w*|olmayip|uygulanmam\w*|uygulanmaz\w*|"
    r"kesilmem\w*|kesilmez\w*|yapilmam\w*|yapilmaz\w*|yer\s+almam\w*|gecmem\w*|gecmez\w*|"
    r"nitelig\w*\s+(?:tasimam\w*|olma\w*|degil\w*)|soz\s+konusu\s+degil\w*|alinamaz|mumkun\s+degil\w*)|"
    r"(?:yok|degil|bulunmamaktadir|icermemektedir|yer\s+almamaktadir)\s*[:.]?\s*(?:stopaj|tevkifat)|"
    r"kesinti\w*\s+(?:bir\s+)?(?:stopaj|tevkifat)\s+degil"
    r")\b"
)


def detect_financial_term_contradictions(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    *,
    question: str = "",
) -> list[str]:
    """Banka iskonto/erken ödeme dekontundaki anapara ve faiz+BSMV kesintisinin yanlış stopaj/maliyet yorumunu yakalar."""
    if not answer or not answer.strip() or not evidence_entries:
        return []

    doc_texts = [
        str(e.get("text") or e.get("content") or e.get("snippet") or "")
        for e in evidence_entries
        if isinstance(e, dict) and str(e.get("source_type") or "archive").strip().lower() not in {"web", "clock"}
    ]
    if not doc_texts:
        return []
    ev_fold = re.sub(r"\s+", " ", _fold_tr("\n".join(doc_texts)))

    is_discount_receipt = (
        "iskonto edilen" in ev_fold
        and ("vergi dahil kesinti" in ev_fold or "kesinti tutari" in ev_fold)
        and "net odenen" in ev_fold
        and ("faiz orani" in ev_fold or "vade tarihi" in ev_fold or "vinov" in ev_fold)
    )
    if not is_discount_receipt:
        return []
    if "stopaj" in ev_fold or "tevkifat" in ev_fold:
        return []

    # Anapara - Kesinti = Net Ödenen dengesi sağlanıyorsa kesin iskonto dekontudur
    num_pat = r"(?:(?:tl|try)\s*)?(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)"
    m_p = re.search(rf"iskonto\s+edilen\s+tutar(?:\s*\([^)]*\))?\s*[:|]?\s*{num_pat}", ev_fold)
    m_d = re.search(rf"(?:vergi\s+dahil\s+kesinti\s+tutari|kesinti\s+tutari)(?:\s*\([^)]*\))?\s*[:|]?\s*{num_pat}", ev_fold)
    m_n = re.search(rf"net\s+odenen\s+tutar(?:\s*\([^)]*\))?\s*[:|]?\s*{num_pat}", ev_fold)
    if m_p and m_d and m_n:
        p_dec, _ = _parse_arith_decimal(m_p.group(1))
        d_dec, _ = _parse_arith_decimal(m_d.group(1))
        n_dec, _ = _parse_arith_decimal(m_n.group(1))
        if p_dec is not None and d_dec is not None and n_dec is not None:
            if abs((p_dec - d_dec) - n_dec) > Decimal("0.02"):
                return []

    ans_clean = _strip_markdown_sources_footer(answer)
    sentences = [s.strip() for s in re.split(r"[\r\n]+|(?<=[.!?])\s+", ans_clean) if s.strip()]
    errors: list[str] = []
    seen: set[str] = set()

    principal_tokens = []
    if m_p:
        principal_tokens.append(m_p.group(1))
        p_canon = _canonical_num(m_p.group(1))
        if p_canon:
            principal_tokens.append(p_canon)
            if p_canon.isdigit() and len(p_canon) >= 4:
                principal_tokens.append(f"{int(p_canon):,}".replace(",", "."))

    for sent in sentences:
        sf = _fold_tr(sent)
        if not sf:
            continue
        has_stopaj_neg = bool(_DISCOUNT_RECEIPT_STOPAJ_NEG_RE.search(sf))
        if not has_stopaj_neg and re.search(r"\b(?:stopaj\w*|tevkifat\w*|1a\s+dilekce\w*|ymm\s+(?:sinir\w*|rapor\w*))\b", sf):
            msg = (
                "Finansal terim çelişkisi: Ekli iskonto/erken ödeme dekontunda 'stopaj' veya 'tevkifat' yer almadığı "
                "ve kesinti tutarı faiz + BSMV olduğu halde yanıt kesintiyi stopaj olarak nitelendirdi veya ilgisiz stopaj iade mevzuatı sundu."
            )
            if msg not in seen:
                seen.add(msg)
                errors.append(msg)

        # İskonto edilen anapara payının erken ödeme maliyeti/faizi olarak sunulmasını yakala
        if "anapara" not in sf and not re.search(r"\b(?:uzerinden|icin|hesap|×|\*)\b", sf):
            has_prin_ref = "iskonto edilen tutar" in sf or any(pt in sf for pt in principal_tokens)
            if has_prin_ref and re.search(
                r"\b(?:erken\s+odeme\s+(?:maliyet\w*|faiz\w*)|faiz\s+maliyet\w*|toplam\s+maliyet\w*|maliyetidir|faizidir)\b",
                sf,
            ):
                msg = (
                    "Finansal terim çelişkisi: İskonto edilen tutar erken ödenen/iskonto edilen anapara payı olduğu halde "
                    "yanıt bunu faiz veya erken ödeme maliyeti olarak nitelendirdi."
                )
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)

    return errors


_STATUTORY_CLAIM_RE = re.compile(
    r"\b(?:"
    r"asgari\s+ucret\s+(?:gelir\s+vergisi|gv|damga\s+vergisi|dv)?\s*istisna\w*|"
    r"202[4-9]\s+(?:yili\s+)?(?:gelir\s+vergisi\s+)?tarife\w*|"
    r"202[4-9]\s+(?:yili\s+)?vergi\s+dilim\w*|"
    r"(?:1\.|birinci|2\.|ikinci)\s*(?:gelir\s+vergisi\s+)?dilim\w*|"
    r"gider\s+vergileri\s+kanunu|6802\s+sayili|"
    r"193\s+sayili\s+gelir\s+vergisi|"
    r"finansman\s+gideri\s+olarak\s+(?:yazil\w*|indiril\w*|dikkate)|"
    r"stopaj\s+iade\w*\s+(?:mevzuat\w*|dilekce\w*|sinir\w*|alinabilir)|"
    r"1a\s+dilekce\w*"
    r")\b"
)
_STATUTORY_CAVEAT_RE = re.compile(
    r"\b(?:"
    r"resmi\s+mevzuat\s+kaynag\w*\s+(?:ile|yla)?\s*(?:teyit|dogrulan)\w*\s*(?:edilmedi|edilemedi|edilmemistir)|"
    r"tablo\s+farkindan\s+turetil\w*|farktan\s+turetil\w*|"
    r"mevzuat\s+kaynagiyla\s+teyit\s+edilmelidir|"
    r"resmi\s+kaynakla\s+dogrulanmamistir"
    r")\b"
)


def detect_statutory_citation_gaps(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    *,
    citations: Optional[Sequence[dict[str, Any]]] = None,
) -> list[str]:
    """Yasal vergi tarifesi, asgari ücret istisnası veya BSMV/vergi mevzuatı iddialarında web/arşiv kaynağı varlığını denetler."""
    if not answer or not answer.strip() or not evidence_entries:
        return []

    has_statutory_ev = any(
        isinstance(e, dict)
        and str(e.get("source_type") or "archive").strip().lower() in {"web", "archive"}
        and bool(str(e.get("text") or e.get("content") or e.get("snippet") or e.get("url") or "").strip())
        for e in evidence_entries
    )
    if not has_statutory_ev and citations:
        has_statutory_ev = any(
            isinstance(c, dict)
            and str(c.get("source_type") or "archive").strip().lower() in {"web", "archive"}
            for c in citations
        )
    if has_statutory_ev:
        return []

    ans_fold = _fold_tr(_strip_markdown_sources_footer(answer))
    if not _STATUTORY_CLAIM_RE.search(ans_fold):
        return []

    # Yalnızca ekli belgeye (attached) dayanıp hiçbir web/arşiv mevzuat kaynağına bağlanmadan kesin yasal tutar/hüküm sunuluyorsa reddet
    if _STATUTORY_CAVEAT_RE.search(ans_fold) and not re.search(
        r"\b(?:193\s+sayili|6802\s+sayili|gider\s+vergileri\s+kanunu|asgari\s+ucret\s+istisnasi\s+tutari?\s*(?:olan|:)?\s*\d)\b",
        ans_fold,
    ):
        return []

    return [
        "Mevzuat kaynaklandırma eksikliği: Yasal vergi tarifesi, asgari ücret GV/DV istisna tutarı veya BSMV/vergi mevzuatı "
        "hükümleri için doğrulanmış bir web veya arşiv mevzuat kaynağı `citations` listesinde yer almıyor."
    ]


def _is_archive_only_off_topic_or_short(
    question: str,
    evidence_entries: Sequence[dict[str, Any]],
) -> bool:
    """Arşiv kanıtlarının yalnızca kısa özet formu veya konu dışı/yanlış taraf/HQ-only kayıtlardan oluşup oluşmadığını belirler."""
    arch = [
        e for e in (evidence_entries or ())
        if isinstance(e, dict) and str(e.get("source_type") or "archive") not in {"web", "clock", "vault", "attached"}
    ]
    if not arch:
        return False
    if _has_only_short_tender_evidence([e for e in arch if str(e.get("source_type") or "archive") != "email"]):
        return True
    if not question:
        return False
    return all(_is_citation_or_evidence_domain_mismatched(e, question=question) for e in arch)


def verify_answer_claims(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    calculations: Optional[Sequence[dict[str, Any]]] = None,
    knowledge_type: str = "archive",
    question: str = "",
    citations: Optional[Sequence[dict[str, Any]]] = None,
    prepared_context: Optional[Any] = None,
    search_incomplete: bool = False,
) -> ValidationReport:
    """Yanıtı sayısal dayanak, varlık-tutar eşleşmesi ve koşul kutupluluğu açısından denetler."""
    if not answer or not answer.strip():
        return ValidationReport(
            verified=False,
            numeric_verified=False,
            semantic_verified=False,
            warnings=["Boş yanıt doğrulamadan geçemedi."],
        )

    if knowledge_type == "general":
        return ValidationReport(
            verified=True,
            numeric_verified=True,
            semantic_verified=True,
        )

    source_blob = "\n".join(
        f"{e.get('text') or e.get('content') or e.get('snippet') or ''}\n"
        f"| {e.get('file_name') or ''} | {e.get('file_path') or ''} | {e.get('doc_id') or ''} | {e.get('section_id') or ''} "
        f"| {e.get('section_title') or ''} | {e.get('page_number') or ''} "
        f"| {e.get('sheet_name') or ''} | {e.get('cell_address') or ''} | {e.get('doc_period') or ''} | {e.get('source_value') or ''}"
        for e in evidence_entries
    )
    if not source_blob.strip():
        return ValidationReport(
            verified=False,
            numeric_verified=False,
            semantic_verified=False,
            warnings=["Arşiv/web kanıt bloğu olmadan olgusal iddia doğrulanamadı."],
        )

    bad_nums = unsupported_numbers(answer, source_blob, calculations=calculations)
    arith_errs = detect_arithmetic_contradictions(answer)
    attr_errs = detect_entity_amount_mismatches(answer, evidence_entries, calculations=calculations)
    attr_errs.extend(detect_person_profile_attribution_errors(answer, evidence_entries))
    attr_errs.extend(
        detect_case_and_person_attribution_errors(
            answer,
            evidence_entries,
            question=question,
            prepared_context=prepared_context,
        )
    )
    attr_errs.extend(
        detect_site_attribution_errors(
            answer,
            evidence_entries,
            question=question,
            prepared_context=prepared_context,
        )
    )
    attr_errs.extend(
        detect_uncited_or_ungrounded_doc_claims(
            answer,
            evidence_entries,
            citations=citations,
            question=question,
        )
    )
    attr_errs.extend(
        detect_ungrounded_mail_attachment_or_claim_errors(
            answer,
            evidence_entries,
            knowledge_type=knowledge_type,
        )
    )
    attr_errs.extend(
        detect_financial_term_contradictions(
            answer,
            evidence_entries,
            question=question,
        )
    )
    attr_errs.extend(
        detect_statutory_citation_gaps(
            answer,
            evidence_entries,
            citations=citations,
        )
    )
    if question:
        attr_errs.extend(detect_contradicted_missing_info_claims(answer, evidence_entries, question))
    attr_errs = list(dict.fromkeys(attr_errs))
    pol_errs = detect_polarity_inversions(answer, source_blob)
    pol_errs.extend(detect_sign_inversions(answer, evidence_entries, calculations=calculations))
    pol_errs.extend(detect_procedural_completion_contradictions(answer, evidence_entries))
    pol_errs = list(dict.fromkeys(pol_errs))

    warnings: list[str] = []
    if bad_nums:
        warnings.append(f"Kaynakta veya doğrulanmış hesaplamalarda bulunmayan sayısal değerler tespit edildi: {', '.join(bad_nums)}.")
    warnings.extend(arith_errs)
    warnings.extend(attr_errs)
    warnings.extend(pol_errs)

    scope_incomplete_blocked = False
    if _has_unqualified_absolute_absence_claim(answer) and (
        search_incomplete or _is_archive_only_off_topic_or_short(question, evidence_entries)
    ):
        scope_incomplete_blocked = True
        scope_warn = (
            "Tarama kapsamı sınırlı, araç bütçesi/limiti kesilmiş veya yalnızca konu dışı/kısa özet kanıt mevcut "
            "olduğundan arşiv geneli için mutlak yokluk doğrulanamadı."
        )
        if scope_warn not in warnings:
            warnings.append(scope_warn)

    num_ok = (not bad_nums) and (not arith_errs)
    sem_ok = (not attr_errs) and (not pol_errs) and (not scope_incomplete_blocked)
    return ValidationReport(
        verified=num_ok and sem_ok,
        numeric_verified=num_ok,
        semantic_verified=sem_ok,
        unsupported_numbers=bad_nums,
        attribution_errors=attr_errs,
        polarity_errors=pol_errs,
        warnings=warnings,
        arithmetic_errors=arith_errs,
    )


_FOLDER_PERSON_SKIP = frozenset({
    "genel", "arsiv", "diger", "sablon", "ortak", "ihale", "teklif", "ornek", "tum",
})

_CASE_PERSON_STOPWORDS = frozenset({
    "dava", "davasi", "davasini", "davasinda", "davada", "davaya", "davanin",
    "dosya", "dosyasi", "dosyasini", "dosyasinda", "dosyada",
    "durusma", "durusmada", "durusmanin", "durusmasi", "tutanak", "tutanagi",
    "bilirkisi", "bilir", "kisi", "davali", "davalilar", "davalilari", "davaci",
    "mahkeme", "mahkemesi", "mahkemesinde", "sgk", "sicil",
    "santiye", "santiyesi", "santiyede", "proje", "projesi", "projede",
    "ihale", "teklif", "sahibi", "sahibinin", "gecmisi", "form", "formu",
    "rapor", "raporu", "karar", "kararlar", "hangi", "neler", "nedir",
    "ozet", "ozetle", "ozetlermisin", "listele", "bul", "getir",
    "bana", "lutfen", "icin", "adina", "adli", "isimli", "hakkinda",
    "ile", "ve", "veya", "bu", "su", "o", "son", "ilk", "yeni", "eski",
    "tum", "butun", "acaba", "peki", "onceki", "ilgili",
    "bagcilar", "mahmutbey", "talu", "tekstil", "gokturk", "inter", "yapi",
    "merkez", "mika", "taskinlar", "istanbul", "bakirkoy", "osmaniye",
    "beykoz", "atakoy", "alibeykoy", "dilovasi", "zambak",
    "madde", "maddedeki", "siradaki", "sonraki", "kapanis", "kapandi",
    "tarih", "tarihi", "tarihte", "duzenlendimi", "duzenlendi", "alindi",
})

_HQ_ADDRESS_BRIDGE_RE = (
    r"(?:[\s,;:/\-|]*(?:"
    r"34218|"
    r"(?:d[iı][sş]|i[cç])\s*kap[iı][^\n]{0,30}|"
    r"(?:kat|blok|daire)\s*[:.]?\s*\d+[^\n]{0,20}|"
    r"(?:posta\s*kodu|pk)\s*[:.]?[^\n]{0,24}|"
    r"(?:tel|faks|fax|pbx|gsm|web|e-?posta|mail|ticaret\s*sicil|mersis|vergi(?:\s*dairesi)?|v\.?d\.?|www\.|https?://|info@)[^\n]{0,110}"
    r")){0,6}"
)
_HQ_ADDRESS_RE = re.compile(
    r"(?:"
    r"mahmutbey\s*(?:mh\.?|mah(?:allesi|\.)?)?\s*2471\.?\s*"
    r"(?:sk\.?|sok\.?|sokak|cad\.?|cadde)?\s*"
    r"(?:d[iı][sş]\s*kap[iı]\s*(?:no\s*)?[:.]?\s*18(?:\s*/\s*\d+)?|no\s*[:.]?\s*18(?:\s*/\s*\d+)?)?"
    + _HQ_ADDRESS_BRIDGE_RE +
    r"(?:[\s,/\-]*(?:ba[gğ]c[iı]lar\s*[/,\-]?\s*[iİı]stanbul|[iİı]stanbul\s*[/,\-]?\s*ba[gğ]c[iı]lar|ba[gğ]c[iı]lar))?"
    r"|"
    r"2471\.?\s*(?:(?:sk\.?|sok\.?|sokak)\s*(?:d[iı][sş]\s*kap[iı]\s*(?:no\s*)?[:.]?\s*18(?:\s*/\s*\d+)?|no\s*[:.]?\s*18(?:\s*/\s*\d+)?)?|(?:d[iı][sş]\s*kap[iı]\s*(?:no\s*)?[:.]?\s*18(?:\s*/\s*\d+)?|no\s*[:.]?\s*18(?:\s*/\s*\d+)?))"
    + _HQ_ADDRESS_BRIDGE_RE +
    r"(?:[\s,/\-]*(?:ba[gğ]c[iı]lar\s*[/,\-]?\s*[iİı]stanbul|[iİı]stanbul\s*[/,\-]?\s*ba[gğ]c[iı]lar|ba[gğ]c[iı]lar))?"
    r")",
    re.IGNORECASE,
)

_SITE_GENERIC_WORDS = frozenset({
    "bagcilar", "mahmutbey", "istanbul", "santiye", "santiyesi", "santiyede",
    "proje", "projesi", "projede", "mah", "mahalle", "ada", "parsel",
    "sgk", "dosya", "dosyasi", "kapandi", "kapanis", "madde", "maddedeki",
    "tarih", "tarihi", "tarihte", "hangi", "nedir", "ve", "ile", "vergi",
    "borcu", "yoktur", "hizmet", "fisi", "belge", "belgesi",
})

_KNOWN_OTHER_SITE_MARKERS = (
    "gokturk", "inter yapi", "merkez", "mika", "taskinlar",
    "beykoz", "atakoy", "alibeykoy", "zambak", "dilovasi", "catalca",
)

_INDIRECT_NON_LAWSUIT_CUES = (
    "dekont", "maas", "ucret", "bordro", "hakedis", "metraj", "mazot",
    "geoteknik", "zemin etud", "presiyometre", "sondaj", "kuyu",
)

_CASE_COURT_RE = re.compile(
    r"\b([A-Za-zÇĞİÖŞÜçğıöşü]{3,25}(?:\s+\d{1,2}\.)?\s+"
    r"(?:İş|Is|Asliye\s+Hukuk|Asliye\s+Ticaret|Sulh\s+Hukuk|Ağır\s+Ceza|Agir\s+Ceza|Asliye\s+Ceza|İdare|Idare|Vergi)\s+"
    r"Mahkeme(?:si(?:'?[a-zçğıöşü]{1,4})?|sine|sinde|since|si)?)\b",
    re.IGNORECASE,
)

_CASE_DOCKET_RE = re.compile(
    r"\b((?:19|20)\d{2}\s*/\s*\d{1,6})\s*(?:E\.?|Esas(?:\s*No)?)?\b",
    re.IGNORECASE,
)


def _tr_title_word(word: str) -> str:
    if not word:
        return ""
    head = word[0]
    if head == "i":
        head_u = "İ"
    elif head == "ı":
        head_u = "I"
    else:
        head_u = head.upper()
    rest = word[1:].replace("İ", "i").replace("I", "ı").lower()
    return head_u + rest


def _tr_title_display(phrase: str) -> str:
    return " ".join(_tr_title_word(w) for w in str(phrase or "").split() if w)


def _extract_folder_path(file_path: str, *, tail_parts: int = 0) -> str:
    """Dosya yolundan klasör yolunu (veya son N anlamlı klasör bileşenini) çıkarır."""
    raw = str(file_path or "").strip()
    if not raw:
        return ""
    parts = [p for p in re.split(r"[\\/]+", raw) if p and p != "."]
    if len(parts) < 2:
        return ""
    parent_parts = parts[:-1]
    if tail_parts > 0:
        return "/".join(parent_parts[-tail_parts:])
    stripped = re.sub(r"[\\/][^\\/]+$", "", raw).strip()
    return stripped or "/".join(parent_parts)


_ARCHIVE_DOMAIN_ANCHORS = frozenset({
    "projeler", "guncel projeler", "santiyeler", "aapasif",
    "davalar", "dava dosyalari", "davalarimiz",
})


def _narrow_archive_rel_path(
    file_path: str,
    *,
    tail_parts: int = 3,
    is_dir: bool = False,
) -> str:
    """Mutlak kök ve geçici test dizinlerini dışlayıp arşiv-içi göreli yolu döndürür."""
    raw = str(file_path or "").strip()
    if not raw:
        return ""
    parts = [p.strip() for p in re.split(r"[\\/]+", raw) if p.strip() and p.strip() != "."]
    if not parts:
        return ""
    dir_parts = parts if is_dir else parts[:-1]

    for idx in range(len(dir_parts) - 1, -1, -1):
        if _fold_tr(dir_parts[idx]) in _ARCHIVE_DOMAIN_ANCHORS:
            return "/".join(parts[idx:])

    for idx in range(len(dir_parts) - 1, -1, -1):
        if _fold_tr(dir_parts[idx]) in {"archive", "arsiv"}:
            if idx + 1 < len(parts):
                return "/".join(parts[idx + 1:])
            break

    is_abs = bool(re.match(r"^[A-Za-z]:", raw) or raw.startswith(("/", "\\")))
    if not is_abs:
        return "/".join(parts)

    clean_dirs: list[str] = []
    skip_next_test_dir = False
    for seg in dir_parts:
        seg_f = _fold_tr(seg)
        if re.match(r"^[a-z]:$", seg_f) or seg_f in {"users", "tmp", "temp", "appdata", "local"}:
            continue
        if seg_f.startswith(("pytest-of-", "pytest-")):
            clean_dirs.clear()
            skip_next_test_dir = True
            continue
        if skip_next_test_dir and seg_f.startswith("test_"):
            skip_next_test_dir = False
            continue
        skip_next_test_dir = False
        clean_dirs.append(seg)
    kept_dirs = clean_dirs[-tail_parts:] if tail_parts > 0 else clean_dirs
    if is_dir:
        return "/".join(kept_dirs)
    return "/".join(kept_dirs + [parts[-1]])


def _extract_davalar_person_from_path(file_path: str) -> Optional[str]:
    """`DAVALAR/<Kişi Adı>/...` klasör yapısından dava tarafı kişi adını çıkarır."""
    raw = str(file_path or "").strip()
    if not raw:
        return None
    parts = [p.strip() for p in re.split(r"[\\/]+", raw) if p.strip() and p.strip() != "."]
    for idx, part in enumerate(parts[:-1]):
        p_fold = _fold_tr(part)
        if p_fold in {"davalar", "dava dosyalari", "davalarimiz"}:
            if idx + 1 < len(parts):
                cand = parts[idx + 1].strip()
                if not cand or re.search(r"\.[a-z0-9]{2,5}$", cand, re.IGNORECASE):
                    continue
                cand_clean = re.sub(r"\s*\([^)]*\)$", "", cand).strip(" _-")
                cand_fold = _fold_tr(cand_clean)
                if not cand_fold or cand_fold in _FOLDER_PERSON_SKIP:
                    continue
                alpha_toks = [t for t in re.findall(r"[a-z]+", cand_fold) if len(t) >= 2]
                if len(alpha_toks) >= 2:
                    return _tr_title_display(cand_clean)
    return None


def _names_match_folded(name_a: str, name_b: str) -> bool:
    """İki kişi adının Türkçe katlama sonrası aynı kişiyi gösterip göstermediğini denetler."""
    toks_a = [
        t for t in re.findall(r"[a-z]+", _fold_tr(name_a))
        if len(t) >= 2 and t not in _CASE_PERSON_STOPWORDS
    ]
    toks_b = [
        t for t in re.findall(r"[a-z]+", _fold_tr(name_b))
        if len(t) >= 2 and t not in _CASE_PERSON_STOPWORDS
    ]
    if len(toks_a) < 2 or len(toks_b) < 2:
        return False
    set_a, set_b = set(toks_a), set(toks_b)
    if set_a == set_b:
        return True
    return all(t in set_b for t in set_a) or all(t in set_a for t in set_b)


def _is_lawsuit_query_text(text: str) -> bool:
    """Sorunun veya ifadenin dava / duruşma / bilirkişi / davalı bağlamında olup olmadığını belirler."""
    norm = _fold_tr(text or "")
    if not norm:
        return False
    return bool(
        re.search(
            r"\b(?:da?ava\w*|durusma\w*|mahkeme\w*|bilirkisi\w*|bilir\s*kisi\w*|"
            r"davali\w*|davaci\w*|tutanak\w*|tutanag\w*|esas\s*no|tahkikat\w*|talimat\w*|tanik\w*)\b",
            norm,
        )
    )


def _extract_case_person_and_context(text: str) -> dict[str, Any]:
    """Metinden küçük harfli kişi adlarını ve mahkeme/esas no dava bağlamını çıkarır."""
    raw = " ".join(str(text or "").split())
    if not raw:
        return {"person": None, "court": None, "docket_no": None}

    court: Optional[str] = None
    m_court = _CASE_COURT_RE.search(raw)
    if m_court:
        c_raw = m_court.group(1).strip()
        c_fold = _fold_tr(c_raw)
        if not c_fold.startswith(("ilgili ", "yetkili ", "gorevli ", "bir ", "is ")):
            c_clean = re.sub(r"mahkeme\w*$", "Mahkemesi", c_raw, flags=re.IGNORECASE)
            court = " ".join(c_clean.split())

    docket_no: Optional[str] = None
    if court or _is_lawsuit_query_text(raw) or "esas" in _fold_tr(raw):
        m_doc = _CASE_DOCKET_RE.search(raw)
        if m_doc:
            docket_no = re.sub(r"\s+", "", m_doc.group(1))

    person: Optional[str] = None
    patterns = (
        r"(?:davac[ıi]|daval[ıi]|personel|ad[ıi]\s*soyad[ıi]|ki[şs]i)\s*[:\-]\s*"
        r"([A-Za-zÇĞİÖŞÜçğıöşü]{2,20}(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]{2,20}){1,2})",
        r"\b([A-Za-zÇĞİÖŞÜçğıöşü]{2,20}(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]{2,20}){1,2})"
        r"(?:['’]?(?:[ıiuü]n|n[ıiuü]n|[ae]|y[ae]|d[ae]|t[ae]))?\s+"
        r"(?:dava\s*dosyas\w*|davas\w*|da?ava\b|durusma\w*|tutanag\w*|tutanağ\w*|"
        r"bilirkisi\w*|bilir\s*kisi\w*|davali\w*|davalı\w*|davaci\w*|davacı\w*|"
        r"sgk\b|sicil\b|bordro\w*|maas\w*|maaş\w*|ad[ıi]na|adina|i[çc]in|icin|isimli|adl[ıi]|adli|hakk[ıi]nda|hakkinda)\b",
        r"\b([A-Za-zÇĞİÖŞÜçğıöşü]{2,20}(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]{2,20}){1,2})['’](?:[ıiuü]n|n[ıiuü]n)\s+"
        r"(?=.{0,65}\b(?:mahkeme\w*|da?ava\w*|durusma\w*|bilirkisi\w*|bilir\s*kisi\w*|tutanak\w*|dosya\w*|davali\w*|davaci\w*)\b)",
    )
    for pat in patterns:
        for m in re.finditer(pat, raw, flags=re.IGNORECASE):
            cand = m.group(1).strip()
            toks = [t for t in re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü]+", cand)]
            while toks and _fold_tr(toks[0]) in _CASE_PERSON_STOPWORDS:
                toks.pop(0)
            while toks and _fold_tr(toks[-1]) in _CASE_PERSON_STOPWORDS:
                toks.pop()
            if not (2 <= len(toks) <= 3):
                continue
            if any(_fold_tr(t) in _CASE_PERSON_STOPWORDS or len(t) < 2 for t in toks):
                continue
            person = _tr_title_display(" ".join(toks))
            break
        if person:
            break

    return {"person": person, "court": court, "docket_no": docket_no}


def _is_short_tender_form_entry(ev: dict[str, Any]) -> bool:
    """Kanıtın kısa ihale / dava geçmişi özeti formu (Form No.2 vb.) olup olmadığını saptar."""
    if not isinstance(ev, dict):
        return False
    fn_fp = _fold_tr(f"{ev.get('file_name') or ''} {ev.get('file_path') or ''} {ev.get('folder_path') or ''}")
    txt = str(ev.get("text") or ev.get("content") or ev.get("snippet") or ev.get("excerpt") or "").strip()
    txt_f = _fold_tr(txt)
    total_chars = int(ev.get("total_chars") or len(txt) or 0)
    if total_chars >= 1500 and any(k in txt_f for k in ("durusma", "tutanak", "tahkikat", "geregi dusunuldu")):
        return False
    if any(k in fn_fp or k in txt_f for k in ("form no.2", "form no 2", "teklif sahibinin dava gecmisi", "dava gecmisi")):
        return True
    if 0 < total_chars < 1000 and any(k in fn_fp or k in txt_f for k in ("ihale", "teklif", "antrepo", "form")):
        return True
    return False


def _has_only_short_tender_evidence(evidence_entries: Sequence[dict[str, Any]]) -> bool:
    arch = [
        e for e in (evidence_entries or ())
        if isinstance(e, dict) and str(e.get("source_type") or "archive") not in {"web", "clock", "email", "vault"}
    ]
    return bool(arch) and all(_is_short_tender_form_entry(e) for e in arch)


def _extract_target_site_info(
    question: str,
    prepared_context: Optional[Any] = None,
) -> tuple[str, list[str]]:
    """Sorgu veya oturum bağlamından hedef şantiye/proje adını ve ayırt edici belirteçlerini çıkarır."""
    candidates: list[str] = []
    if prepared_context is not None:
        ctx_u = getattr(prepared_context, "context_used", None) or {}
        sess_sum = getattr(prepared_context, "session_summary", None) or ctx_u.get("session_summary") or {}
        ents = sess_sum.get("entities") or {}
        act_filters = getattr(prepared_context, "active_filters", None) or ctx_u.get("active_filters") or {}
        for val in (
            ctx_u.get("active_place"),
            ents.get("current_project"),
            act_filters.get("project_name"),
            act_filters.get("place"),
        ):
            s = str(val or "").strip()
            if s:
                candidates.append(s)

    raw_q = str(question or "").strip()
    if raw_q:
        m_site = re.search(
            r"\b([A-Za-zÇĞİÖŞÜçğıöşü0-9]+(?:\s*[-–]\s*[A-Za-zÇĞİÖŞÜçğıöşü0-9]+)+(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü0-9]+){0,3})\b",
            raw_q,
        )
        if m_site:
            candidates.append(m_site.group(1).strip())
        m_proj = re.search(
            r"\b([A-Za-zÇĞİÖŞÜçğıöşü0-9]+(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü0-9]+){0,3})\s+(?:şantiyesi|santiyesi|şantiyesinde|santiyesinde|projesi|projesinde)\b",
            raw_q,
            flags=re.IGNORECASE,
        )
        if m_proj:
            cand_p = m_proj.group(1).strip()
            if not any(w in _fold_tr(cand_p) for w in ("maddedeki", "siradaki", "numarali", "nolu")):
                candidates.append(cand_p)

    for cand in candidates:
        cand_f = _fold_tr(cand)
        toks = [
            t for t in re.findall(r"[a-z0-9]{3,}", cand_f)
            if t not in _SITE_GENERIC_WORDS and not t.isdigit()
        ]
        if toks:
            return cand, list(dict.fromkeys(toks))
    return "", []


def _is_hq_address_only_site_mismatch(
    ev: dict[str, Any],
    target_site_tokens: Sequence[str],
    query_norm: str = "",
) -> bool:
    """Kanıtın yalnızca şirket merkez adresi üzerinden eşleşen farklı şantiye/merkez belgesi olup olmadığını saptar."""
    q_f = _fold_tr(query_norm or "")
    if any(k in q_f for k in ("merkez adres", "sirket adres", "ofis adres", "iletisim adres", "merkez ofis", "adresimiz", "2471")):
        return False
    raw_fp = str(ev.get("file_path") or "")
    raw_folder = str(ev.get("folder_path") or "")
    narrow_fp = _narrow_archive_rel_path(raw_fp) if raw_fp else ""
    narrow_folder = _narrow_archive_rel_path(raw_folder, is_dir=True) if raw_folder else ""
    ev_path_f = _fold_tr(f"{narrow_fp} {narrow_folder} {ev.get('file_name') or ''}")
    ev_txt_f = _fold_tr(str(ev.get("text") or ev.get("content") or ev.get("snippet") or ev.get("excerpt") or ""))
    has_hq = bool(_HQ_ADDRESS_RE.search(ev_txt_f))
    txt_no_hq = _HQ_ADDRESS_RE.sub(" ", ev_txt_f)

    if not target_site_tokens:
        if not has_hq:
            return False
        loc_hits = [loc for loc in ("bagcilar", "mahmutbey") if loc in q_f]
        if loc_hits and not any(loc in f"{ev_path_f} {txt_no_hq}" for loc in loc_hits):
            return True
        return False

    ev_full_f = f"{ev_path_f} {ev_txt_f}"
    # Hedef şantiyenin ayırt edici belirteçleri geçiyorsa farklı şantiye sayma
    if all(t in ev_full_f for t in target_site_tokens):
        return False
    if any(t in ev_path_f for t in target_site_tokens if len(t) >= 4):
        return False

    hq_only_bagcilar = False
    if has_hq and any(loc in q_f for loc in ("bagcilar", "mahmutbey")):
        if not any(loc in f"{ev_path_f} {txt_no_hq}" for loc in ("bagcilar", "mahmutbey")):
            hq_only_bagcilar = True

    has_other_site = any(m in ev_path_f for m in _KNOWN_OTHER_SITE_MARKERS) or (
        bool(ev_path_f.strip())
        and any(seg in ev_path_f for seg in ("guncel projeler", "aapasif", "santiye", "sgk", "vergi"))
        and not any(t in ev_full_f for t in target_site_tokens)
    )
    return bool(hq_only_bagcilar or (has_other_site and not any(t in ev_full_f for t in target_site_tokens)))


def _is_sentence_disclaiming_attribution(sent_fold: str) -> bool:
    return any(
        cue in sent_fold
        for cue in (
            "ait degil", "ait olmadig", "baska kisi", "farkli kisi", "farkli taraf",
            "farkli santiye", "baska santiye", "ilgisiz", "atfedilemez",
            "eslesmemektedir", "uyusmamaktadir", "uyusmuyor", "reddedil",
            "dava belgesi degil", "yalnizca merkez adresi", "sirket merkez adresi",
            "cikarim yapilamaz", "dayanak olamaz", "dayanak degil",
        )
    )


def detect_procedural_completion_contradictions(
    answer: str,
    evidence_or_source: Sequence[dict[str, Any]] | str,
) -> list[str]:
    """Duruşma tutanağındaki bekleyen talimat/erteleme hükümleriyle çelişen 'tamamlandı/sonuçlandı' iddialarını yakalar."""
    if not answer or not answer.strip():
        return []
    if isinstance(evidence_or_source, str):
        src_text = evidence_or_source
    else:
        src_text = "\n".join(
            str(e.get("text") or e.get("content") or e.get("snippet") or "")
            for e in (evidence_or_source or ())
            if isinstance(e, dict)
        )
    src_fold = _fold_tr(src_text)
    if not src_fold:
        return []

    pending_re = re.compile(
        r"\b(?:beklenmesine|bekleniyor|beklenmektedir|cevap\s+yok\w*|cevap\s+gelme\w*|"
        r"donus\w*\s+beklen\w*|ertelendi\w*|ertelenmistir|birakildigi\s+goruldu|"
        r"birakilmistir|talimatin\s+donusu\w*|henuz\s+(?:duzenlenmedi|tamamlanmadi|alinmadi))\b"
    )
    if not pending_re.search(src_fold):
        return []

    pos_completion_re = re.compile(
        r"\b(?:tamamlandi\w*|tamamlanmistir|sonuclandi\w*|sonuclanmistir|bitirildi\w*)\b"
    )
    clause_neg_re = re.compile(
        r"\b(?:tamamlanmadi\w*|tamamlanmamis\w*|sonuclanmadi\w*|sonuclanmamis\w*|"
        r"bitirilmedi\w*|degildir|degil|olmadigi|henuz|beklenmektedir|bekleniyor|"
        r"yapilmadi\w*|duzenlenmedi\w*|bulunamadi|bulunmamaktadir|yoktur|kullanilamaz|aksine)\b"
    )
    proc_domain_re = re.compile(
        r"\b(?:tanik\w*|dinleme\w*|beyan\w*|talimat\w*|bilirkisi\w*|durusma\w*|tahkikat\w*|rapor\w*|islem\w*)\b"
    )

    src_clauses = [c.strip() for c in re.split(r"[\n\r.;!?]+", src_fold) if c.strip()]
    errors: list[str] = []
    seen: set[str] = set()

    for raw_line in str(answer).splitlines():
        line_clean = re.sub(r"^\s*(?:[-*•#]+|\d+[.)])\s*", "", raw_line).strip()
        if not line_clean:
            continue
        for cl in re.split(r"[.;!?]+", line_clean):
            cl_f = _fold_tr(cl.strip())
            if not cl_f or not pos_completion_re.search(cl_f):
                continue
            # Cümle/madde düzeyinde olumsuzlama varsa ("tamamlanmadı", "henüz tamamlanmamıştır", "bekleniyor") çelişki sayma
            if clause_neg_re.search(cl_f) or _is_sentence_disclaiming_attribution(cl_f):
                continue
            if not proc_domain_re.search(cl_f):
                continue
            cl_stems = {
                w[:5] for w in re.findall(r"[a-z]{4,}", cl_f)
                if w not in _POLARITY_STOPWORDS
            }
            # Kaynakta aynı konuda olumlu tamamlanma var mı?
            src_has_matching_pos = any(
                pos_completion_re.search(sc)
                and not clause_neg_re.search(sc)
                and (not cl_stems or any(st in sc for st in cl_stems))
                for sc in src_clauses
            )
            if src_has_matching_pos:
                continue
            msg = (
                "Süreç durumu çelişkisi: Tutanak/kanıt metni bekleyen talimat, cevapsız müzekkere veya erteleme içerirken "
                f"yanıt tamamlandığını iddia etti ('{cl.strip()[:140]}')."
            )
            if msg not in seen:
                seen.add(msg)
                errors.append(msg)
    return errors


def detect_case_and_person_attribution_errors(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    *,
    question: str = "",
    prepared_context: Optional[Any] = None,
) -> list[str]:
    """Kişi/dava aidiyetini, mahkeme/esas tutarlılığını, kısa form abartısını ve dolaylı belge çıkarımını denetler."""
    if not answer or not answer.strip() or not evidence_entries:
        return []

    ans_body = _strip_markdown_sources_footer(answer)
    ans_fold = _fold_tr(ans_body)
    q_fold = _fold_tr(question or "")

    q_case = _extract_case_person_and_context(question)
    ans_case = _extract_case_person_and_context(ans_body)

    target_person = q_case.get("person")
    target_court = q_case.get("court")
    target_docket = q_case.get("docket_no")

    if prepared_context is not None:
        ctx_u = getattr(prepared_context, "context_used", None) or {}
        sess_sum = getattr(prepared_context, "session_summary", None) or ctx_u.get("session_summary") or {}
        ents = sess_sum.get("entities") or {}
        act_case = ents.get("active_case") or {}
        if not target_person:
            res_p = ctx_u.get("resolved_persons") or ents.get("resolved_persons") or []
            if res_p:
                target_person = str(res_p[0])
            elif ents.get("active_person"):
                target_person = str(ents["active_person"])
            elif ents.get("person_history"):
                target_person = str(ents["person_history"][-1].get("value") or "") or None
        if not target_court and act_case.get("court"):
            target_court = str(act_case["court"])
        if not target_docket and act_case.get("docket_no"):
            target_docket = str(act_case["docket_no"])

    if not target_person and ans_case.get("person") and _is_lawsuit_query_text(f"{question} {ans_body}"):
        # Yanıtta geçen ilk pozitif kişi adını hedef al (eğer feragat cümlesi değilse)
        target_person = ans_case["person"]

    # Hedef kişiye ait kısa form/evraktan mahkeme adı öğren
    if target_person and not target_court:
        for ev in evidence_entries:
            if not isinstance(ev, dict):
                continue
            ev_fp = str(ev.get("file_path") or ev.get("folder_path") or "")
            dp = _extract_davalar_person_from_path(ev_fp)
            if dp and not _names_match_folded(target_person, dp):
                continue
            ev_txt = str(ev.get("text") or ev.get("content") or ev.get("snippet") or "")
            if _names_match_folded(target_person, ev_txt) or _fold_tr(target_person) in _fold_tr(ev_txt):
                ev_c = _extract_case_person_and_context(ev_txt)
                if ev_c.get("court"):
                    target_court = ev_c["court"]
                    if ev_c.get("docket_no") and not target_docket:
                        target_docket = ev_c["docket_no"]
                    break

    errors: list[str] = []
    seen: set[str] = set()

    def _add(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            errors.append(msg)

    ans_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", ans_body) if s.strip()]
    pos_ans_sents = [s for s in ans_sents if not _is_sentence_disclaiming_attribution(_fold_tr(s))]
    pos_ans_fold = _fold_tr(" ".join(pos_ans_sents))

    # 1. DAVALAR/<Farklı Kişi> aidiyet denetimi
    if target_person:
        for ev in evidence_entries:
            if not isinstance(ev, dict):
                continue
            ev_fp = str(ev.get("file_path") or ev.get("folder_path") or "")
            dp = _extract_davalar_person_from_path(ev_fp)
            if dp and not _names_match_folded(target_person, dp):
                dp_fold = _fold_tr(dp)
                disclaimed = any(
                    _is_sentence_disclaiming_attribution(_fold_tr(s))
                    and (dp_fold in _fold_tr(s) or _fold_tr(str(ev.get("file_name") or "")) in _fold_tr(s) or "belge" in _fold_tr(s))
                    for s in ans_sents
                )
                if not disclaimed:
                    _add(
                        f"Kişi/dava aidiyet çelişkisi: '{ev.get('file_name') or 'Belge'}' belgesi "
                        f"('DAVALAR/{dp}') hedef kişi '{target_person}' ile uyuşmuyor."
                    )

    # 2. Mahkeme / Esas No çelişkisi (olumlu cümlelerde farklı mahkeme/esas no atanması)
    if target_court and pos_ans_sents:
        tgt_court_f = _fold_tr(target_court)
        for s in pos_ans_sents:
            s_c = _extract_case_person_and_context(s)
            if s_c.get("court") and _fold_tr(s_c["court"]) != tgt_court_f:
                _add(
                    f"Mahkeme/dava çelişkisi: '{target_person or 'Hedef dava'}' için beklenen mahkeme "
                    f"'{target_court}' iken yanıtta '{s_c['court']}' atfedildi."
                )
            if target_docket and s_c.get("docket_no") and s_c["docket_no"] != target_docket:
                _add(
                    f"Esas numarası çelişkisi: Hedef dava '{target_docket}' iken yanıtta '{s_c['docket_no']}' kullanıldı."
                )

    # 3. Kısa ihale / dava geçmişi formunun tam dava dosyası gibi sunulması
    arch_evs = [
        e for e in evidence_entries
        if isinstance(e, dict) and str(e.get("source_type") or "archive") not in {"web", "clock", "email", "vault"}
    ]
    if arch_evs and _has_only_short_tender_evidence(arch_evs) and _is_lawsuit_query_text(f"{question} {ans_body}"):
        non_missing_pos_fold = _fold_tr(
            " ".join(s for s in pos_ans_sents if not _sentence_indicates_missing_info(_fold_tr(s)))
        )
        has_exaggeration = any(
            k in non_missing_pos_fold
            for k in (
                "dava dosyasina ulasilmistir", "dava dosyasi ozeti", "tam dava dosyasi",
                "durusma tutanagina gore", "bilirkisi raporu duzenlen",
            )
        )
        discloses_short_scope = any(
            k in ans_fold
            for k in ("form no", "ihale", "kisa ozet", "dava gecmisi formu", "tam dava dosyasi")
        ) and any(
            k in ans_fold
            for k in ("bulunmamaktadir", "bulunamadi", "mevcut degil", "yer almamaktadir", "yalnizca", "sadece", "sinirli")
        )
        if has_exaggeration and not discloses_short_scope:
            _add(
                "Belge kapsamı abartısı: Yalnızca kısa ihale/dava geçmişi formu (Form No.2) mevcutken "
                "tam dava dosyası/tutanağı varmış gibi sunuldu."
            )

    # 4. Dolaylı belgelerden (dekont/hakediş/metraj/mazot/geoteknik) dava/davalı/bilirkişi çıkarımı
    if _is_lawsuit_query_text(question) and pos_ans_sents:
        direct_lawsuit_blob = _fold_tr(
            " ".join(
                f"{e.get('file_name') or ''} {e.get('file_path') or ''} {e.get('text') or ''}"
                for e in arch_evs
                if not _is_short_tender_form_entry(e)
                and not any(
                    ind in _fold_tr(f"{e.get('file_name') or ''} {e.get('file_path') or ''} {e.get('folder_path') or ''}")
                    for ind in _INDIRECT_NON_LAWSUIT_CUES
                )
            )
        )
        ans_missing_only = answer_indicates_missing_info(" ".join(pos_ans_sents))
        tgt_p_toks = set(re.findall(r"[a-z]+", _fold_tr(target_person or "")))
        for ev in arch_evs:
            ev_name_fp = _fold_tr(f"{ev.get('file_name') or ''} {ev.get('file_path') or ''} {ev.get('folder_path') or ''}")
            if not any(ind in ev_name_fp for ind in _INDIRECT_NON_LAWSUIT_CUES):
                continue
            ev_raw_txt = f"{ev.get('file_name') or ''} {ev.get('text') or ev.get('content') or ev.get('snippet') or ''}"
            ev_fn_stem = re.sub(r"\.[a-z0-9]{2,5}$", "", _fold_tr(str(ev.get("file_name") or ""))).strip()
            used_ind_cue = any(ind in pos_ans_fold for ind in _INDIRECT_NON_LAWSUIT_CUES)
            used_ev_name = bool(ev_fn_stem and len(ev_fn_stem) >= 5 and ev_fn_stem in pos_ans_fold)
            # Yanıtta "maaş/dekont/hakediş" kelimesi geçmese bile dolaylı belgeden gelen özel firma/şantiye/kısaltma
            # (ör. RYS, SONAR, Beykoz, Ataköy) doğrudan dava kanıtı olmadan olumlu iddiada kullanılmışsa yakala
            acronyms_and_markers = {
                _fold_tr(tok) for tok in re.findall(r"\b[A-ZÇĞİÖŞÜ]{2,12}\b", ev_raw_txt)
            } | {
                m for m in _KNOWN_OTHER_SITE_MARKERS if m in _fold_tr(ev_raw_txt)
            }
            dist_markers = {
                t for t in acronyms_and_markers
                if len(t) >= 3
                and t not in _CASE_PERSON_STOPWORDS
                and t not in _SITE_GENERIC_WORDS
                and t not in _INDIRECT_NON_LAWSUIT_CUES
                and t not in tgt_p_toks
                and t not in q_fold
                and t not in direct_lawsuit_blob
                and t not in {
                    "sgk", "uyap", "form", "kdv", "tckn", "iban", "banka", "sube",
                    "odeme", "tutar", "toplam", "isveren", "calisan", "personel",
                    "insaat", "muhendislik", "ticaret", "sanayi", "sirket", "sirketi",
                    "anonim", "limited", "turkiye", "sayfa", "adres", "hesap",
                }
            }
            used_indirect_entity = bool(
                not ans_missing_only
                and any(re.search(rf"\b{re.escape(t)}\b", pos_ans_fold) for t in dist_markers)
            )
            if used_ind_cue or used_ev_name or used_indirect_entity:
                _add(
                    f"Dolaylı belge çıkarımı: Dava/davalı/bilirkişi yanıtında ilgisiz '{ev.get('file_name')}' "
                    "belgesinden çıkarım yapılamaz."
                )

    return errors


def detect_site_attribution_errors(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    *,
    question: str = "",
    prepared_context: Optional[Any] = None,
) -> list[str]:
    """Hedef şantiye ile farklı şantiye/merkez belgelerinin merkez adresi yüzünden karıştırılmasını yakalar."""
    if not answer or not answer.strip() or not evidence_entries:
        return []
    target_site, site_tokens = _extract_target_site_info(question, prepared_context=prepared_context)
    if not site_tokens:
        return []

    ans_body = _strip_markdown_sources_footer(answer)
    ans_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", ans_body) if s.strip()]
    pos_ans_sents = [s for s in ans_sents if not _is_sentence_disclaiming_attribution(_fold_tr(s))]
    if not pos_ans_sents:
        return []
    pos_ans_fold = _fold_tr(" ".join(pos_ans_sents))
    q_fold = _fold_tr(question or "")

    errors: list[str] = []
    seen: set[str] = set()
    for ev in evidence_entries:
        if not isinstance(ev, dict):
            continue
        if str(ev.get("source_type") or "archive") in {"web", "clock", "email", "vault"}:
            continue
        if not _is_hq_address_only_site_mismatch(ev, site_tokens, query_norm=q_fold):
            continue

        ev_txt_f = _fold_tr(str(ev.get("text") or ev.get("content") or ev.get("snippet") or ""))
        ev_dates = set(re.findall(r"\b\d{1,2}[./]\d{1,2}[./](?:19|20)\d{2}\b", ev_txt_f))
        ans_dates = set(re.findall(r"\b\d{1,2}[./]\d{1,2}[./](?:19|20)\d{2}\b", pos_ans_fold))
        ev_fn_f = _fold_tr(str(ev.get("file_name") or ""))
        raw_ev_fp = str(ev.get("file_path") or "")
        raw_ev_fld = str(ev.get("folder_path") or "")
        narrow_ev_fp = (
            _narrow_archive_rel_path(raw_ev_fp)
            if raw_ev_fp
            else (_narrow_archive_rel_path(raw_ev_fld, is_dir=True) if raw_ev_fld else "")
        )
        ev_path_f = _fold_tr(narrow_ev_fp)
        path_tags = [m for m in _KNOWN_OTHER_SITE_MARKERS if m in f"{ev_fn_f} {ev_path_f}"]

        claims_from_mismatch = bool(
            (ev_dates & ans_dates)
            or (ev_fn_f and len(ev_fn_f) >= 6 and ev_fn_f in pos_ans_fold)
            or any(tag in pos_ans_fold for tag in path_tags)
            or (
                any(t in pos_ans_fold for t in site_tokens)
                and any(k in pos_ans_fold for k in ("kapanis", "kapandi", "sgk", "hizmet fisi", "sicil"))
                and not answer_indicates_missing_info(" ".join(pos_ans_sents))
            )
        )
        if claims_from_mismatch:
            msg = (
                f"Şantiye aidiyet çelişkisi: '{ev.get('file_name')}' (klasör='{ev.get('file_path') or ''}') "
                f"hedef şantiye '{target_site}' yerine farklı şantiye/merkez kaydına aittir."
            )
            if msg not in seen:
                seen.add(msg)
                errors.append(msg)
    return errors


def _extract_doc_claim_names_from_item(
    item: dict[str, Any],
    *,
    include_file_name: bool = True,
    include_email_attachments: bool = True,
) -> set[str]:
    """Atıf veya kanıt öğesinden belge/ek dosya adlarını normalize ederek çıkarır."""
    names: set[str] = set()
    if not isinstance(item, dict):
        return names
    if include_file_name:
        fn_raw = str(item.get("file_name") or "").strip()
        if fn_raw:
            names.add(_fold_tr(fn_raw))
            if "/ Ek:" in fn_raw or "/Ek:" in fn_raw:
                ek_part = re.split(r"/\s*Ek\s*:\s*", fn_raw, maxsplit=1)[-1].strip()
                if ek_part:
                    names.add(_fold_tr(ek_part))
    if include_email_attachments:
        att_fn = str(item.get("attachment_filename") or "").strip()
        if att_fn:
            names.add(_fold_tr(att_fn))
        for list_key in ("attachment_names", "unreadable_attachments", "unreadable_mail_attachments"):
            vals = item.get(list_key)
            if isinstance(vals, (list, tuple, set)):
                for v in vals:
                    v_name = str(v.get("filename") if isinstance(v, dict) else v or "").strip()
                    if v_name:
                        names.add(_fold_tr(v_name))
    return {n for n in names if n}


def detect_uncited_or_ungrounded_doc_claims(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    *,
    citations: Optional[Sequence[dict[str, Any]]] = None,
    question: str = "",
) -> list[str]:
    """Citations dışında kalan belgelere veya kanıtlarda geçmeyen olgulara dayanan iddiaları yakalar."""
    if not answer or not answer.strip():
        return []
    ans_body = _strip_markdown_sources_footer(answer)
    ans_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", ans_body) if s.strip()]
    pos_ans_sents = [s for s in ans_sents if not _is_sentence_disclaiming_attribution(_fold_tr(s))]
    if not pos_ans_sents:
        return []
    pos_text = "\n".join(pos_ans_sents)
    pos_fold = _fold_tr(pos_text)

    errors: list[str] = []
    seen: set[str] = set()

    if citations:
        cited_dids = {int(c["doc_id"]) for c in citations if isinstance(c, dict) and c.get("doc_id") is not None}
        cited_names: set[str] = set()
        for c in citations:
            if isinstance(c, dict):
                cited_names.update(
                    _extract_doc_claim_names_from_item(c, include_file_name=True, include_email_attachments=True)
                )
        ev_names: set[str] = set()
        ev_email_att_names: set[str] = set()
        for e in (evidence_entries or ()):
            if not isinstance(e, dict):
                continue
            ev_names.update(
                _extract_doc_claim_names_from_item(e, include_file_name=True, include_email_attachments=True)
            )
            is_email_ev = (
                str(e.get("source_type") or "").strip().lower() == "email"
                or e.get("email_message_id") is not None
                or bool(e.get("attachment_filename"))
                or bool(e.get("unreadable_attachments"))
            )
            if is_email_ev:
                ev_email_att_names.update(
                    _extract_doc_claim_names_from_item(e, include_file_name=False, include_email_attachments=True)
                )
                fn_ev = str(e.get("file_name") or "").strip()
                if fn_ev and ("/ Ek:" in fn_ev or "/Ek:" in fn_ev):
                    ek_part = re.split(r"/\s*Ek\s*:\s*", fn_ev, maxsplit=1)[-1].strip()
                    if ek_part:
                        ev_email_att_names.add(_fold_tr(ek_part))
        for m_did in re.finditer(r"\bdoc_id\s*=\s*(\d+)\b", pos_text, flags=re.IGNORECASE):
            did_val = int(m_did.group(1))
            if did_val not in cited_dids:
                msg = f"Kaynaksız belge atfı: Yanıtta citations listesinde bulunmayan doc_id={did_val} kullanıldı."
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)
        known_names = (cited_names if cited_names else ev_names) | ev_email_att_names
        for m_fn in re.finditer(
            r"\b([A-Za-zÇĞİÖŞÜçğıöşü0-9_\-. ]{3,60}\.(?:pdf|docx?|xlsx?|csv|txt))\b",
            pos_text,
            flags=re.IGNORECASE,
        ):
            fn_f = _fold_tr(m_fn.group(1).strip())
            if fn_f and not any(fn_f == kn or fn_f.endswith(" " + kn) for kn in known_names):
                msg = f"Kaynaksız belge atfı: Yanıtta citations dışında kalan '{m_fn.group(1).strip()}' belgesine dayalı iddia yer aldı."
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)

    # Kısa ihale formunda geçmeyen ekstra saha/görev iddiaları (ör. kaynaksız "formen" notu)
    arch_evs = [
        e for e in (evidence_entries or ())
        if isinstance(e, dict) and str(e.get("source_type") or "archive") not in {"web", "clock", "email", "vault", "attached"}
    ]
    if arch_evs and _has_only_short_tender_evidence(arch_evs) and _is_lawsuit_query_text(question):
        src_fold = _fold_tr(" ".join(str(e.get("text") or "") for e in arch_evs))
        q_fold = _fold_tr(question or "")
        for ungrounded_cue in ("formen", "kalfa", "santiye sefi", "maas bordro", "icra takibi"):
            if ungrounded_cue in pos_fold and ungrounded_cue not in src_fold and ungrounded_cue not in q_fold:
                msg = f"Kaynaksız iddia: '{ungrounded_cue}' ifadesi eldeki kanıt belgesinde yer almıyor."
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)

    return errors


_MAIL_ATT_CLAIM_CUE_RE = re.compile(
    r"\b(?:ekinde(?:ki)?|ekteki|ekli|ek\s+(?:dosya\w*|teklif\w*|belge\w*|pdf\w*|excel\w*|tablo\w*)|"
    r"ekte\s+(?:yer\s+alan|bulunan|sunulan|iletilen|gonderilen))\b"
)
_MAIL_ATT_INSPECT_VERB_RE = re.compile(
    r"\b(?:incelen\w*|okun\w*|gorul\w*|goruntulen\w*|degerlendiril\w*|analiz\s+edil\w*|icermekte\w*|detaylar\w*|tespit\s+edil\w*)\b"
)
_MAIL_CLAIM_NEGATION_RE = re.compile(
    r"\b(?:okunama\w*|inceleneme\w*|ulasilama\w*|erisim\s+yok|erisileme\w*|bulunamadi\w*|"
    r"bulunmamaktadir|bulunmamakta|mevcut\s+degil|yer\s+almamakta\w*|yer\s+almadi\w*|"
    r"belirtilmemis\w*|bilgisi\s+yok|yoktur|eksik|alinamadi\w*|cekilemedi\w*|atilamadi\w*|"
    r"atlan\w*|aciklanamadi\w*|dogrulanamadi\w*|desteklenmemektedir)\b"
)


def detect_ungrounded_mail_attachment_or_claim_errors(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    *,
    knowledge_type: str = "archive",
) -> list[str]:
    """E-posta kaynaklı yanıtlarda okunmamış ek inceleme beyanlarını ve kaynaksız SUT/fiyat artış gerekçelerini yakalar."""
    if not answer or not answer.strip():
        return []
    email_evs = [
        e for e in (evidence_entries or ())
        if isinstance(e, dict) and str(e.get("source_type") or "").strip().lower() == "email"
    ]
    if not email_evs and str(knowledge_type or "").strip().lower() != "email":
        return []

    has_ok_mail_attachment = any(
        str(e.get("attachment_status") or "").strip().lower() == "ok"
        and bool(str(e.get("text") or e.get("excerpt") or "").strip())
        for e in email_evs
    )
    attached_file_names = {
        _fold_tr(str(e.get("file_name") or ""))
        for e in (evidence_entries or ())
        if isinstance(e, dict)
        and str(e.get("source_type") or "").strip().lower() == "attached"
        and str(e.get("file_name") or "").strip()
    }
    src_fold = _fold_tr(
        " ".join(
            f"{e.get('text') or e.get('content') or e.get('snippet') or ''} {e.get('file_name') or ''}"
            for e in (evidence_entries or ())
            if isinstance(e, dict)
        )
    )

    pos_text = _strip_markdown_sources_footer(answer)
    sentences = [s.strip() for s in re.split(r"[\r\n]+|(?<=[.!?])\s+", pos_text) if s.strip()]
    errors: list[str] = []
    seen: set[str] = set()

    for sent in sentences:
        sent_fold = _fold_tr(sent)
        if not sent_fold:
            continue
        is_negated = bool(_MAIL_CLAIM_NEGATION_RE.search(sent_fold))

        if (
            not has_ok_mail_attachment
            and not is_negated
            and _MAIL_ATT_CLAIM_CUE_RE.search(sent_fold)
            and _MAIL_ATT_INSPECT_VERB_RE.search(sent_fold)
        ):
            refers_chat_att = any(fn and fn in sent_fold for fn in attached_file_names)
            if not refers_chat_att:
                msg = (
                    "Kanıtsız e-posta eki beyanı: Kanıt havuzunda okunmuş (status='ok') e-posta eki içeriği "
                    "bulunmadığı halde yanıtta ek içeriğinin incelendiği ifade edildi."
                )
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)

        if not is_negated and re.search(r"\b(?:sut|saglik\s+uygulama\s+teblig\w*)\b", sent_fold):
            if "sut" not in src_fold and "saglik uygulama teblig" not in src_fold:
                msg = (
                    "Kanıtsız SUT beyanı: Kaynak e-posta veya belgelerde yer almayan "
                    "'SUT / Sağlık Uygulama Tebliği' gerekçesi yanıtta kullanıldı."
                )
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)

        if (
            not is_negated
            and re.search(r"\b(?:enflasyon\w*|yas\s+grup\w*|fiyat\s+artis\w*)\b", sent_fold)
            and re.search(r"\b(?:baz\s+alin\w*|guncellen\w*|artiril\w*|nedeniyle|sebebiyle|kaynakli|dayanilarak)\b", sent_fold)
        ):
            matched_cues = [
                cue for cue in ("enflasyon", "yas grup", "fiyat artis")
                if cue in sent_fold
            ]
            if matched_cues and not any(cue in src_fold for cue in matched_cues):
                msg = (
                    "Kanıtsız fiyat artış gerekçesi: Kaynak e-posta veya belgelerde yer almayan "
                    "enflasyon/yaş grubu/fiyat artış gerekçesi yanıtta sunuldu."
                )
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)

    return errors


def _normalize_grounding_passage(text: str) -> str:
    """Boşluk, satır sonu ve kısa çizgi farklarını birleştirirken tutar, ondalık işareti, birim, tarih ve olumsuzluk anlamını korur."""
    if not text:
        return ""
    folded = _fold_tr(str(text))
    # Satır sonu tirelemelerini birleştir, noktalamada sayısal ondalık/binlik işaretlerini (100.000, 0,6, 10.04.2013) koru
    folded = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", folded)
    folded = re.sub(r"\s+", " ", folded).strip()
    return folded


def _passage_contains_excerpt(location_passage: str, excerpt: str) -> bool:
    """Alıntının (excerpt) belirli konum pasajında (sayfa, bölüm veya hücre satırı) gerçekten yer alıp almadığını denetler.

    Tutar, ondalık işareti, birim, tarih ve olumsuzluk ekleri korunur.
    """
    exc_norm = _normalize_grounding_passage(excerpt)
    loc_norm = _normalize_grounding_passage(location_passage)
    if not exc_norm or not loc_norm:
        return False

    # 1) Alıntıda geçen tüm sayı/tarih belirteçleri konum pasajında da birebir veya eşdeğer sayısal değerle bulunmalı
    exc_nums = unsupported_numbers(excerpt, location_passage)
    if exc_nums:
        return False

    # 2) Alıntı ile konum pasajı arasında kutupluluk (olumlu/olumsuz) çelişkisi olmamalı
    if detect_polarity_inversions(excerpt, location_passage):
        return False

    # 3) Doğrudan normalize alt dizge eşleşmesi veya anlamlı sözcük kapsaması (>= %75)
    exc_words = re.findall(r"[a-z0-9.,/%]+", exc_norm)
    loc_words_str = " ".join(re.findall(r"[a-z0-9.,/%]+", loc_norm))
    exc_words_str = " ".join(exc_words)
    if exc_words_str and exc_words_str in loc_words_str:
        return True

    probe = " ".join(exc_words[:8]).strip()
    if len(probe) >= 18 and probe in loc_words_str:
        return True

    sig_words = [w for w in exc_words if len(w) >= 3]
    if not sig_words:
        return exc_words_str in loc_words_str
    loc_word_set = set(re.findall(r"[a-z0-9.,/%]+", loc_norm))
    hit_cnt = sum(1 for w in sig_words if w in loc_word_set or w in loc_words_str)
    return (hit_cnt / len(sig_words)) >= 0.75


def _resolve_citation_location_passage(
    catalog: Any,
    hit: dict[str, Any],
    resolved_version_id: Optional[int],
) -> tuple[str, Optional[str], dict[str, Any]]:
    """Atfın gösterdiği somut konumdaki (PDF sayfa/bölüm veya Excel sayfa+hücre/satır) metni çözer.

    Dönüş: `(status, passage_text, location_meta)`
    - `status`: `'resolved'` | `'unverifiable'` | `'not_found'`
    """
    if hit.get("_synthetic_test"):
        loc_map = hit.get("_location_passages") or {}
        cited_page = hit.get("page_number")
        cited_sheet = hit.get("sheet_name") or hit.get("section_title")
        cited_cell = hit.get("cell_address") or hit.get("cell_range") or hit.get("row_key")
        if cited_cell and cited_sheet and f"{cited_sheet}!{cited_cell}" in loc_map:
            return "resolved", str(loc_map[f"{cited_sheet}!{cited_cell}"]), {"kind": "excel_cell", "key": f"{cited_sheet}!{cited_cell}"}
        if cited_cell and cited_cell in loc_map:
            return "resolved", str(loc_map[cited_cell]), {"kind": "excel_cell", "key": str(cited_cell)}
        if cited_page is not None and (cited_page in loc_map or str(cited_page) in loc_map):
            val = loc_map.get(cited_page) if cited_page in loc_map else loc_map.get(str(cited_page))
            return "resolved", str(val or ""), {"kind": "pdf_page", "page_number": int(cited_page)}
        if "_location_text" in hit:
            if hit["_location_text"] is None:
                return "unverifiable", None, {"kind": "missing_location"}
            return "resolved", str(hit["_location_text"]), {"kind": "synthetic_location"}
        if cited_page is None and not cited_sheet and not cited_cell and not hit.get("section_id"):
            return "unverifiable", None, {"kind": "no_location_specified"}
        return "not_found", "", {"kind": "synthetic_missing"}

    if catalog is None or resolved_version_id is None:
        return "unverifiable", None, {"kind": "no_catalog_or_version"}

    doc_id = int(hit.get("doc_id") or 0)
    if not doc_id:
        return "unverifiable", None, {"kind": "no_doc_id"}

    lvl = int(hit.get("level") or 3)
    sid = hit.get("source_id")
    cited_page = hit.get("page_number")
    cited_sec_id = str(hit.get("section_id") or "").strip()
    cited_sec_title = str(hit.get("section_title") or "").strip()
    cited_sheet = str(hit.get("sheet_name") or "").strip()
    cited_cell = str(hit.get("cell_address") or hit.get("cell_range") or "").strip()
    cited_row_idx = hit.get("row_index")

    # 1) Excel yapılandırılmış tablo/hücre kontrolü
    doc_row = catalog.get_document_by_id(doc_id)
    file_name = str((doc_row or {}).get("file_name") or hit.get("file_name") or "").lower()
    is_excel = file_name.endswith((".xlsx", ".xls", ".csv")) or bool(cited_sheet or cited_cell or cited_row_idx is not None)

    if is_excel and (cited_sheet or cited_cell or cited_row_idx is not None):
        matched_cells: list[str] = []
        # Önce katalogdaki gerçek `cells` tablosuna bak
        try:
            cell_rows = catalog._conn.execute(
                """
                SELECT sheet_name, cell_address, row_index, col_index, raw_value, column_header, cached_value
                FROM cells
                WHERE doc_id = ? AND version_id = ?
                ORDER BY sheet_name, row_index, col_index
                """,
                (doc_id, int(resolved_version_id)),
            ).fetchall()
        except Exception:
            cell_rows = []

        if cell_rows:
            rows_by_sheet_and_row: dict[tuple[str, int], list[sqlite3.Row]] = {}
            for cr in cell_rows:
                sh_name = str(cr["sheet_name"] or "")
                r_idx = int(cr["row_index"] or 0)
                rows_by_sheet_and_row.setdefault((sh_name, r_idx), []).append(cr)

            for cr in cell_rows:
                sh_name = str(cr["sheet_name"] or "")
                c_addr = str(cr["cell_address"] or "").strip()
                r_idx = int(cr["row_index"] or 0)
                if cited_sheet and _fold_tr(cited_sheet) not in _fold_tr(sh_name):
                    continue
                if cited_cell:
                    if _fold_tr(cited_cell) != _fold_tr(c_addr):
                        continue
                    row_peers = rows_by_sheet_and_row.get((sh_name, r_idx), [cr])
                    row_ctx = " | ".join(
                        f"{p['column_header'] or p['cell_address']}: {p['cached_value'] if p['cached_value'] not in (None, '') else p['raw_value']}"
                        for p in row_peers
                    )
                    val_str = cr["cached_value"] if cr["cached_value"] not in (None, "") else cr["raw_value"]
                    matched_cells.append(f"{sh_name}!{c_addr} = {val_str} ({row_ctx})")
                elif cited_row_idx is not None:
                    if r_idx != int(cited_row_idx):
                        continue
                    val_str = cr["cached_value"] if cr["cached_value"] not in (None, "") else cr["raw_value"]
                    matched_cells.append(f"{sh_name}!{c_addr} ({cr['column_header'] or ''}): {val_str}")
                else:
                    val_str = cr["cached_value"] if cr["cached_value"] not in (None, "") else cr["raw_value"]
                    matched_cells.append(f"{sh_name}!{c_addr} ({cr['column_header'] or ''}): {val_str}")

            if matched_cells:
                return "resolved", "\n".join(matched_cells), {"kind": "excel_cells", "sheet_name": cited_sheet, "cell": cited_cell}
            return "not_found", "", {"kind": "excel_cell_not_found", "sheet_name": cited_sheet, "cell": cited_cell}

        # Yedek: varsa `structured_tables` tablosunu da kontrol et
        try:
            t_rows = catalog._conn.execute(
                "SELECT sheet_name, headers_json, rows_json FROM structured_tables WHERE doc_id = ? AND version_id = ?",
                (doc_id, int(resolved_version_id)),
            ).fetchall()
        except Exception:
            t_rows = []
        if t_rows:
            for tr in t_rows:
                sh_name = str(tr["sheet_name"] or "")
                if cited_sheet and _fold_tr(cited_sheet) not in _fold_tr(sh_name):
                    continue
                try:
                    headers = json.loads(tr["headers_json"] or "[]")
                    rows_data = json.loads(tr["rows_json"] or "[]")
                except Exception:
                    headers, rows_data = [], []
                if cited_cell and re.fullmatch(r"([A-Za-z]+)(\d+)", cited_cell):
                    col_letters, row_num_str = re.fullmatch(r"([A-Za-z]+)(\d+)", cited_cell).groups()
                    col_idx = 0
                    for ch in col_letters.upper():
                        col_idx = col_idx * 26 + (ord(ch) - ord("A") + 1)
                    col_idx -= 1
                    r_idx = int(row_num_str) - 2
                    if 0 <= r_idx < len(rows_data):
                        row_val = rows_data[r_idx]
                        if isinstance(row_val, dict):
                            keys = list(row_val.keys())
                            cell_val = row_val.get(headers[col_idx]) if col_idx < len(headers) else (row_val.get(keys[col_idx]) if col_idx < len(keys) else "")
                            row_context = " | ".join(f"{k}: {v}" for k, v in row_val.items())
                            matched_cells.append(f"{sh_name}!{cited_cell} = {cell_val} ({row_context})")
                        elif isinstance(row_val, list) and 0 <= col_idx < len(row_val):
                            hdr = headers[col_idx] if col_idx < len(headers) else f"Col{col_idx}"
                            row_context = " | ".join(str(x) for x in row_val)
                            matched_cells.append(f"{sh_name}!{cited_cell} ({hdr}) = {row_val[col_idx]} ({row_context})")
                elif cited_row_idx is not None:
                    r_idx = int(cited_row_idx)
                    if 0 <= r_idx < len(rows_data):
                        matched_cells.append(json.dumps(rows_data[r_idx], ensure_ascii=False))
                else:
                    matched_cells.append(f"{sh_name}: " + " ".join(str(h) for h in headers) + " " + json.dumps(rows_data[:30], ensure_ascii=False))
            if matched_cells:
                return "resolved", "\n".join(matched_cells), {"kind": "excel_structured", "sheet_name": cited_sheet, "cell": cited_cell}

    # 2) PDF / DOCX sayfa veya bölüm bazlı chunk çözümlemesi
    if cited_page is not None and int(cited_page) > 0:
        p_num = int(cited_page)
        c_rows = catalog._conn.execute(
            """
            SELECT text, section_id, section_title, page_number
            FROM chunks
            WHERE doc_id = ? AND version_id = ? AND page_number = ?
            ORDER BY chunk_index
            """,
            (doc_id, int(resolved_version_id), p_num),
        ).fetchall()
        if c_rows:
            passage = "\n".join(f"{r['section_title'] or ''} {r['text'] or ''}" for r in c_rows)
            return "resolved", passage, {"kind": "page_chunks", "page_number": p_num, "chunk_count": len(c_rows)}

        # Bölüm profillerinde page_start <= p_num <= page_end kontrolü
        sp_rows = catalog._conn.execute(
            """
            SELECT summary, section_title, page_start, page_end
            FROM section_profiles
            WHERE doc_id = ? AND version_id = ? AND page_start IS NOT NULL AND page_start <= ? AND COALESCE(page_end, page_start) >= ?
            """,
            (doc_id, int(resolved_version_id), p_num, p_num),
        ).fetchall()
        if sp_rows:
            passage = "\n".join(f"{r['section_title'] or ''} {r['summary'] or ''}" for r in sp_rows)
            return "resolved", passage, {"kind": "page_section_profiles", "page_number": p_num}

        return "not_found", "", {"kind": "page_not_found", "page_number": p_num}

    # 3) Sayfa numarası yoksa (ör. DOCX veya L2 bölüm) section_id / section_title / source_id üzerinden çöz
    if cited_sec_id or cited_sec_title:
        c_rows = catalog._conn.execute(
            """
            SELECT text, section_id, section_title, page_number
            FROM chunks
            WHERE doc_id = ? AND version_id = ?
            ORDER BY chunk_index
            """,
            (doc_id, int(resolved_version_id)),
        ).fetchall()
        sec_matches: list[str] = []
        target_sec_norm = _fold_tr(cited_sec_title or cited_sec_id)
        for r in c_rows:
            r_sid = str(r["section_id"] or "").strip()
            r_stitle = _fold_tr(str(r["section_title"] or ""))
            if (cited_sec_id and r_sid == cited_sec_id) or (target_sec_norm and target_sec_norm in r_stitle):
                sec_matches.append(f"{r['section_title'] or ''} {r['text'] or ''}")
        if sec_matches:
            return "resolved", "\n".join(sec_matches), {"kind": "section_chunks", "section_id": cited_sec_id, "section_title": cited_sec_title}

    if sid:
        if lvl == 3:
            row = catalog._conn.execute(
                "SELECT text, section_id, section_title, page_number FROM chunks WHERE id = ? AND doc_id = ? AND version_id = ?",
                (int(sid), doc_id, int(resolved_version_id)),
            ).fetchone()
            if row:
                return "resolved", f"{row['section_title'] or ''} {row['text'] or ''}", {
                    "kind": "chunk_by_id",
                    "source_id": int(sid),
                    "page_number": row["page_number"],
                    "section_id": row["section_id"],
                }
        elif lvl == 2:
            row = catalog._conn.execute(
                "SELECT summary, section_id, section_title, page_start, page_end FROM section_profiles WHERE id = ? AND doc_id = ? AND version_id = ?",
                (int(sid), doc_id, int(resolved_version_id)),
            ).fetchone()
            if row:
                # L2 kartının bağlı olduğu bölüm parçalarını da birleştir
                sec_chunks = catalog._conn.execute(
                    "SELECT text FROM chunks WHERE doc_id = ? AND version_id = ? AND section_id = ? ORDER BY chunk_index",
                    (doc_id, int(resolved_version_id), row["section_id"]),
                ).fetchall()
                chunk_txt = "\n".join(str(r["text"] or "") for r in sec_chunks)
                return "resolved", f"{row['section_title'] or ''} {row['summary'] or ''}\n{chunk_txt}", {
                    "kind": "section_profile_by_id",
                    "source_id": int(sid),
                    "page_start": row["page_start"],
                    "page_end": row["page_end"],
                }
        elif lvl == 1:
            # L1 belge özeti belirli bir sayfa/hücre konumu vermez; yalnızca L1 düzeyinde doğrulanabilir
            row = catalog._conn.execute(
                "SELECT overall_summary, subject FROM document_profiles WHERE id = ? AND doc_id = ? AND version_id = ?",
                (int(sid), doc_id, int(resolved_version_id)),
            ).fetchone()
            if row:
                return "unverifiable", f"{row['subject'] or ''} {row['overall_summary'] or ''}", {
                    "kind": "document_level_only",
                    "source_id": int(sid),
                }

    return "unverifiable", None, {"kind": "no_specific_location"}


def verify_citation_location_and_claim(
    catalog: Any,
    question_spec: dict[str, Any],
    citations_or_hits: Sequence[dict[str, Any]],
    answer_text: Optional[str] = None,
    source_vm: Optional[Any] = None,
    calculations: Optional[Sequence[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Düzeltme 3: Arama başarısı, sürüm doğruluğu, konum doğruluğu, konumdaki alıntı doğruluğu ve iddia desteğini ayrı ölçer.

    Her ölçüt için durum: `'passed'` | `'failed'` | `'unverifiable'`.
    Eksik `version_id` ASLA otomatik olarak aktif sürümle doldurulmaz!
    """
    import hashlib

    exp_ids = {int(x) for x in (question_spec.get("expected_doc_ids") or [])}
    exp_names = {str(x).casefold() for x in (question_spec.get("expected_file_names") or [])}
    exp_page = question_spec.get("expected_page")
    exp_section = question_spec.get("expected_section")
    exp_sheet = question_spec.get("expected_sheet")
    exp_cell = question_spec.get("expected_cell")
    exp_version_id = question_spec.get("expected_version_id")
    exp_claims = list(question_spec.get("expected_claims") or [])

    matched_hits: list[dict[str, Any]] = []
    for h in citations_or_hits:
        did = int(h.get("doc_id") or 0)
        fname = str(h.get("file_name") or "").casefold()
        if (did in exp_ids) or (fname and fname in exp_names):
            matched_hits.append(h)

    # 1) Arama Başarısı (Retrieval Hit)
    if not matched_hits:
        return {
            "retrieval_status": "failed",
            "version_status": "unverifiable",
            "location_status": "unverifiable",
            "excerpt_status": "unverifiable",
            "claim_status": "unverifiable" if answer_text is None else "failed",
            "doc_hit": False,
            "version_evaluated": False,
            "version_hit": False,
            "page_evaluated": exp_page is not None,
            "page_hit": False if exp_page is not None else None,
            "section_evaluated": bool(exp_section or exp_sheet or exp_cell),
            "section_hit": False if (exp_section or exp_sheet or exp_cell) else None,
            "excerpt_evaluated": False,
            "excerpt_verified": False,
            "claim_evaluated": answer_text is not None,
            "claim_verified": False if answer_text is not None else None,
            "reasons": ["Beklenen belge arama sonuçlarında/atıflarda bulunamadı."],
        }

    primary = matched_hits[0]
    p_doc_id = int(primary.get("doc_id") or 0)
    reasons: list[str] = []

    # 2) Sürüm Doğruluğu (Version Accuracy) ve Kaynak İzi (Source Trace)
    # KURAL: Bulunamayan sürümü otomatik olarak aktif sürümle ASLA doldurma!
    active_ver = (
        (
            catalog.get_searchable_document_version(p_doc_id)
            if hasattr(catalog, "get_searchable_document_version")
            else catalog.get_active_document_version(p_doc_id)
        )
        if (catalog is not None and p_doc_id)
        else None
    )
    active_ver_id = int(active_ver["id"]) if active_ver and active_ver.get("id") is not None else None
    target_ver_id = int(exp_version_id) if exp_version_id is not None else active_ver_id

    explicit_ver_id = primary.get("version_id")
    resolved_from_source_id: Optional[int] = None
    lvl = primary.get("level")
    sid = primary.get("source_id")
    if catalog is not None and lvl and sid and not primary.get("_synthetic_test"):
        tbl = {1: "document_profiles", 2: "section_profiles", 3: "chunks"}.get(int(lvl))
        if tbl:
            row = catalog._conn.execute(
                f"SELECT doc_id, version_id FROM {tbl} WHERE id = ?",
                (int(sid),),
            ).fetchone()
            if row is None:
                reasons.append(f"Kaynak kaydı ({tbl}#{sid}) katalogda bulunamadı.")
                resolved_from_source_id = -1
            elif int(row["doc_id"]) != p_doc_id:
                reasons.append(f"Kaynak kaydı ({tbl}#{sid}) farklı bir belgeye (doc_id={row['doc_id']} != {p_doc_id}) işaret ediyor.")
                resolved_from_source_id = -1
            elif row["version_id"] is not None:
                resolved_from_source_id = int(row["version_id"])
                if explicit_ver_id is not None and int(explicit_ver_id) != resolved_from_source_id:
                    reasons.append(
                        f"Kaynak kaydı ({tbl}#{sid}) sürümü (version_id={resolved_from_source_id}) "
                        f"atıftaki version_id={explicit_ver_id} ile uyuşmuyor."
                    )
                    resolved_from_source_id = -1

    # Kaynak izi (trace) kontrolü
    trace_mismatch = False
    trace_obj = primary.get("_trace_result")
    if trace_obj is None and source_vm is not None and lvl and sid and not primary.get("_synthetic_test"):
        try:
            sk = primary.get("source_kind") or ("chunk" if (int(lvl) == 3 and resolved_from_source_id is not None) else None)
            if sk == "chunk":
                try:
                    trace_obj = source_vm.trace(int(lvl), int(sid), source_kind="chunk")
                except TypeError:
                    trace_obj = source_vm.trace(int(lvl), int(sid))
            else:
                trace_obj = source_vm.trace(int(lvl), int(sid))
        except Exception as exc:
            trace_obj = {"error": str(exc)}

    if isinstance(trace_obj, dict):
        if trace_obj.get("error"):
            trace_mismatch = True
            reasons.append(f"Kaynak izi çözülemedi: {trace_obj['error']}")
        else:
            tr_inner = trace_obj.get("trace") if isinstance(trace_obj.get("trace"), dict) else trace_obj
            tr_doc_id = tr_inner.get("doc_id")
            tr_ver_id = trace_obj.get("version_id") or tr_inner.get("version_id")
            if tr_doc_id is not None and int(tr_doc_id) != p_doc_id:
                trace_mismatch = True
                reasons.append(f"Kaynak izi ilgisiz belgeye gidiyor (trace.doc_id={tr_doc_id} != {p_doc_id}).")
            if tr_ver_id is not None and target_ver_id is not None and int(tr_ver_id) != int(target_ver_id):
                trace_mismatch = True
                reasons.append(f"Kaynak izi yanlış sürüme gidiyor (trace.version_id={tr_ver_id} != {target_ver_id}).")

    hit_ver_id: Optional[int] = None
    if explicit_ver_id is not None:
        hit_ver_id = int(explicit_ver_id)
    elif resolved_from_source_id is not None and resolved_from_source_id > 0:
        hit_ver_id = resolved_from_source_id

    if trace_mismatch or resolved_from_source_id == -1:
        version_status = "failed"
    elif hit_ver_id is None:
        version_status = "unverifiable"
        reasons.append("Atıfta version_id yok ve source_id üzerinden sürüm çözülemedi (aktif sürümle otomatik doldurulmadı).")
    elif target_ver_id is None:
        # Sentetik testte expected_version_id verilmemiş ama hit_ver_id mevcutsa:
        if primary.get("_synthetic_test") and hit_ver_id > 0:
            version_status = "passed"
        else:
            version_status = "unverifiable"
            reasons.append("Hedef sürüm kimliği belirlenemedi.")
    elif int(hit_ver_id) == int(target_ver_id):
        # Ayrıca katalogda bu sürüm gerçekten bu belgeye mi ait kontrol et
        if catalog is not None and not primary.get("_synthetic_test"):
            ver_row = catalog._conn.execute(
                "SELECT id FROM document_versions WHERE id = ? AND doc_id = ?",
                (int(hit_ver_id), p_doc_id),
            ).fetchone()
            if not ver_row:
                version_status = "failed"
                reasons.append(f"version_id={hit_ver_id} katalogda doc_id={p_doc_id} altında mevcut değil.")
            else:
                version_status = "passed"
        else:
            version_status = "passed"
    else:
        version_status = "failed"
        reasons.append(f"Sürüm uyuşmazlığı: beklenen version_id={target_ver_id}, atıftaki version_id={hit_ver_id}.")

    # 3) Konum Doğruluğu (Location Accuracy) ve 4) Gösterilen Konumdaki Alıntı Doğruluğu (Location Excerpt Grounding)
    has_expected_location = (exp_page is not None) or bool(exp_section) or bool(exp_sheet) or bool(exp_cell)

    best_loc_status = "unverifiable"
    best_exc_status = "unverifiable"
    best_passage_text = ""
    best_excerpt_text = ""
    matched_page = primary.get("page_number")
    matched_section = primary.get("section_title") or primary.get("section_id")
    page_hit: Optional[bool] = False if exp_page is not None else None
    section_hit: Optional[bool] = False if (exp_section or exp_sheet or exp_cell) else None
    verified_evidence_entries: list[dict[str, Any]] = []
    secondary_same_doc_entries: list[dict[str, Any]] = []
    seen_ev_keys: set[tuple[Any, Any, str]] = set()

    for mh in matched_hits:
        mh_ver = mh.get("version_id") or hit_ver_id
        loc_res_status, loc_passage, loc_meta = _resolve_citation_location_passage(catalog, mh, mh_ver)
        raw_exc = str(mh.get("excerpt") or mh.get("snippet") or mh.get("content") or "").strip()

        # Sayfa kontrolü
        this_page_ok: Optional[bool] = None
        if exp_page is not None:
            mp = mh.get("page_number")
            if mp is None and loc_meta.get("page_start") is not None:
                ps = int(loc_meta["page_start"])
                pe = int(loc_meta["page_end"] or ps)
                if ps <= int(exp_page) <= pe:
                    mp = int(exp_page)
            if mp is not None:
                this_page_ok = (int(mp) == int(exp_page))
                if this_page_ok:
                    page_hit = True
                    matched_page = int(mp)
            else:
                this_page_ok = None

        # Bölüm / Excel Sayfa+Hücre kontrolü
        this_sec_ok: Optional[bool] = None
        if exp_cell or exp_sheet:
            c_sheet = str(mh.get("sheet_name") or mh.get("section_title") or "").strip()
            c_cell = str(mh.get("cell_address") or mh.get("cell_range") or mh.get("row_key") or "").strip()
            if not c_sheet and not c_cell:
                this_sec_ok = None
            else:
                sheet_ok = (not exp_sheet) or (_fold_tr(str(exp_sheet)) == _fold_tr(c_sheet))
                cell_ok = (not exp_cell) or (_fold_tr(str(exp_cell)) == _fold_tr(c_cell))
                this_sec_ok = bool(sheet_ok and cell_ok)
                if this_sec_ok:
                    section_hit = True
                    matched_section = f"{c_sheet}!{c_cell}".strip("!")
        elif exp_section:
            exp_sec_norm = _normalize_grounding_passage(str(exp_section))
            exp_tokens = [t for t in re.findall(r"[a-z0-9]+", exp_sec_norm) if len(t) >= 2 and not t.isdigit()]
            cand_sec_str = " ".join([
                str(mh.get("section_title") or ""),
                str(mh.get("section_id") or ""),
                str(loc_passage or ""),
            ])
            cand_norm = _normalize_grounding_passage(cand_sec_str)
            if not cand_norm:
                this_sec_ok = None
            elif exp_sec_norm in cand_norm or (
                exp_tokens and sum(1 for tok in exp_tokens if tok in cand_norm) >= max(1, int(len(exp_tokens) * 0.6))
            ):
                this_sec_ok = True
                section_hit = True
                matched_section = mh.get("section_title") or mh.get("section_id") or str(exp_section)
            else:
                this_sec_ok = False

        # Bu atıf için birleşik konum durumu
        if has_expected_location:
            checks = [c for c in (this_page_ok, this_sec_ok) if c is not None]
            if not checks:
                this_loc_status = "unverifiable"
            elif all(checks) and (
                (exp_page is None or this_page_ok is True)
                and (not (exp_section or exp_sheet or exp_cell) or this_sec_ok is True)
            ):
                this_loc_status = "passed"
            elif any(c is False for c in checks):
                this_loc_status = "failed"
            else:
                this_loc_status = "unverifiable"
        else:
            # Beklenen özel bir sayfa/bölüm etiketi yoksa, atfın kendi gösterdiği konumun katalogda çözülüp çözülmediğine bak
            if loc_res_status == "resolved":
                this_loc_status = "passed"
            elif loc_res_status == "not_found":
                this_loc_status = "failed"
            else:
                this_loc_status = "unverifiable"

        # Bu atıf için gösterilen konumdaki alıntı doğruluğu
        if not raw_exc:
            this_exc_status = "failed"
        elif this_loc_status == "failed" or loc_res_status == "not_found":
            # Gösterilen konum yanlışsa (ör. alıntı Sayfa 7'de ama atıf Sayfa 2 diyorsa) konuma dayalı alıntı BAŞARISIZ!
            this_exc_status = "failed"
        elif loc_res_status != "resolved" or not loc_passage:
            this_exc_status = "unverifiable"
        elif _passage_contains_excerpt(loc_passage, raw_exc):
            this_exc_status = "passed"
        else:
            this_exc_status = "failed"

        if this_loc_status != "failed" and this_exc_status != "failed":
            ev_txt = str(loc_passage or raw_exc or "").strip()
            if ev_txt:
                ev_key = (mh.get("doc_id"), mh.get("page_number"), ev_txt[:120])
                if ev_key not in seen_ev_keys:
                    seen_ev_keys.add(ev_key)
                    verified_evidence_entries.append(
                        {
                            "text": ev_txt,
                            "file_name": mh.get("file_name") or "",
                            "doc_id": mh.get("doc_id") or p_doc_id,
                            "section_id": mh.get("section_id") or "",
                            "section_title": mh.get("section_title") or "",
                            "page_number": mh.get("page_number") or matched_page,
                            "sheet_name": mh.get("sheet_name") or "",
                            "cell_address": mh.get("cell_address") or "",
                            "source_value": mh.get("source_value") or "",
                        }
                    )
        elif loc_res_status == "resolved" and loc_passage and raw_exc and _passage_contains_excerpt(loc_passage, raw_exc):
            secondary_same_doc_entries.append(
                {
                    "text": str(loc_passage).strip(),
                    "file_name": mh.get("file_name") or "",
                    "doc_id": mh.get("doc_id") or p_doc_id,
                    "section_id": mh.get("section_id") or "",
                    "section_title": mh.get("section_title") or "",
                    "page_number": mh.get("page_number"),
                    "sheet_name": mh.get("sheet_name") or "",
                    "cell_address": mh.get("cell_address") or "",
                    "source_value": mh.get("source_value") or "",
                }
            )

        # En iyi eşleşen atfı seç (passed > failed > unverifiable)
        rank_map = {"passed": 3, "failed": 2, "unverifiable": 1}
        if (
            rank_map[this_loc_status] + rank_map[this_exc_status]
            > rank_map[best_loc_status] + rank_map[best_exc_status]
        ):
            best_loc_status = this_loc_status
            best_exc_status = this_exc_status
            best_passage_text = str(loc_passage or "")
            best_excerpt_text = raw_exc

    # Çoklu sayfa/parça içeren aynı belgede birincil beklenen konum geçtiyse diğer çözümlenen sayfaları da ekle
    if secondary_same_doc_entries and best_loc_status != "failed" and best_exc_status != "failed":
        for sec_ent in secondary_same_doc_entries:
            ev_key = (sec_ent.get("doc_id"), sec_ent.get("page_number"), sec_ent["text"][:120])
            if ev_key not in seen_ev_keys:
                seen_ev_keys.add(ev_key)
                verified_evidence_entries.append(sec_ent)

    # Çoklu belge/parça atıflarında diğer atıfların da geçerli konum pasajlarını ekle (yalnızca birincil doğrulama geçerliyse)
    if len(citations_or_hits) > len(matched_hits) and best_loc_status != "failed" and best_exc_status != "failed":
        for oh in citations_or_hits:
            if oh in matched_hits:
                continue
            oh_did = int(oh.get("doc_id") or 0)
            if not oh_did:
                continue
            oh_ver = oh.get("version_id")
            if oh_ver is None and catalog is not None and oh.get("level") and oh.get("source_id") and not oh.get("_synthetic_test"):
                tbl = {1: "document_profiles", 2: "section_profiles", 3: "chunks"}.get(int(oh["level"]))
                if tbl:
                    r_v = catalog._conn.execute(
                        f"SELECT version_id FROM {tbl} WHERE id = ? AND doc_id = ?",
                        (int(oh["source_id"]), oh_did),
                    ).fetchone()
                    if r_v and r_v["version_id"] is not None:
                        oh_ver = int(r_v["version_id"])
            oh_loc_status, oh_passage, _ = _resolve_citation_location_passage(catalog, oh, oh_ver)
            oh_exc = str(oh.get("excerpt") or oh.get("snippet") or oh.get("content") or "").strip()
            if oh_loc_status == "resolved" and oh_passage and oh_exc and _passage_contains_excerpt(oh_passage, oh_exc):
                ev_key = (oh_did, oh.get("page_number"), oh_passage[:120])
                if ev_key not in seen_ev_keys:
                    seen_ev_keys.add(ev_key)
                    verified_evidence_entries.append(
                        {
                            "text": oh_passage,
                            "file_name": oh.get("file_name") or "",
                            "doc_id": oh_did,
                            "section_id": oh.get("section_id") or "",
                            "section_title": oh.get("section_title") or "",
                            "page_number": oh.get("page_number"),
                            "sheet_name": oh.get("sheet_name") or "",
                            "cell_address": oh.get("cell_address") or "",
                            "source_value": oh.get("source_value") or "",
                        }
                    )

    if best_loc_status == "failed":
        reasons.append(
            f"Konum doğrulaması başarısız: beklenen sayfa={exp_page}, bölüm/hücre={exp_section or exp_cell}, "
            f"atıfta gösterilen sayfa={matched_page}, bölüm={matched_section}."
        )
    if best_exc_status == "failed":
        reasons.append("Alıntı (excerpt) boş veya atıfta gösterilen sayfa/hücre konumundaki metinde bulunmuyor.")

    # 5) İddia Düzeyinde Yanıt Desteği (Claim-Level Answer Support)
    claim_status = "unverifiable"
    claim_details: dict[str, Any] = {}
    if answer_text is not None:
        ans_clean = str(answer_text).strip()
        if not ans_clean:
            claim_status = "failed"
            reasons.append("Yanıt metni boş.")
        elif version_status == "failed" or best_loc_status == "failed" or best_exc_status == "failed":
            # Yanlış sürüm, yanlış sayfa veya yanlış hücreye dayanan iddia doğrulanmış sayılamaz!
            claim_status = "failed"
            reasons.append("Atıf sürümü, konumu veya konumdaki alıntı geçersiz olduğundan yanıt iddiası reddedildi.")
        else:
            evidence_passage = best_passage_text or best_excerpt_text
            if not evidence_passage:
                claim_status = "unverifiable"
                reasons.append("İddia doğrulaması için çözümlenmiş konum pasajı bulunamadı.")
            else:
                evidence_entries = verified_evidence_entries or [
                    {
                        "text": evidence_passage,
                        "file_name": primary.get("file_name") or "",
                        "doc_id": p_doc_id,
                        "section_id": primary.get("section_id") or "",
                        "page_number": matched_page,
                    }
                ]
                # Çoklu satır/varlık içeren tablo bağlamı varsa tüm kanıt girişlerini ekle
                if primary.get("_all_evidence_entries"):
                    evidence_entries = list(primary["_all_evidence_entries"])

                ans_for_claims = re.sub(
                    r"\n+---\s*\n+###\s*Dayanak Kaynaklar\b[\s\S]*$",
                    "",
                    ans_clean,
                ).strip() or ans_clean
                val_rep = verify_answer_claims(ans_for_claims, evidence_entries, calculations=calculations)
                claim_details = {
                    "numeric_verified": val_rep.numeric_verified,
                    "semantic_verified": val_rep.semantic_verified,
                    "unsupported_numbers": val_rep.unsupported_numbers,
                    "attribution_errors": val_rep.attribution_errors,
                    "polarity_errors": val_rep.polarity_errors,
                }
                if not val_rep.verified:
                    claim_status = "failed"
                    reasons.extend(val_rep.warnings)
                else:
                    # Etiketli beklenen iddialar (expected_claims) varsa her birinin yanıtta doğru kutuplulukla geçtiğini kontrol et
                    missing_claims: list[str] = []
                    ans_norm = _normalize_grounding_passage(ans_clean)
                    for ec in exp_claims:
                        ec_norm = _normalize_grounding_passage(str(ec))
                        if not ec_norm:
                            continue
                        if detect_polarity_inversions(ans_clean, str(ec)):
                            missing_claims.append(f"Kutupluluk ters: '{ec}'")
                        elif unsupported_numbers(str(ec), ans_clean):
                            missing_claims.append(f"Beklenen sayısal değer yanıtta yok: '{ec}'")
                        elif ec_norm not in ans_norm:
                            ec_toks = [t for t in re.findall(r"[a-z0-9.,/%]+", ec_norm) if len(t) >= 3]
                            if ec_toks and sum(1 for t in ec_toks if t in ans_norm) < max(1, int(len(ec_toks) * 0.6)):
                                missing_claims.append(f"Beklenen hüküm yanıtta eksik: '{ec}'")
                    if missing_claims:
                        claim_status = "failed"
                        reasons.extend(missing_claims)
                    else:
                        # Serbest metinli yanıtta kaynak pasajlarla anlamlı terim/sayı örtüşmesi var mı kontrol et
                        all_ev_blob = "\n".join(str(e.get("text") or "") for e in evidence_entries)
                        ev_norm = _normalize_grounding_passage(all_ev_blob)
                        ev_tokens = {t for t in re.findall(r"[a-z0-9]{4,}", ev_norm) if t not in _POLARITY_STOPWORDS}
                        ans_tokens = {t for t in re.findall(r"[a-z0-9]{4,}", ans_norm) if t not in _POLARITY_STOPWORDS}
                        shared = len(ev_tokens & ans_tokens)
                        if shared >= 2 or exp_claims:
                            claim_status = "passed"
                        else:
                            claim_status = "unverifiable"
                            reasons.append("Serbest metinli yanıtta otomatik kuralın kesin karar verebileceği yeterli somut hüküm örtüşmesi yok (insan incelemesi gerekir).")

    excerpt_hash = (
        hashlib.sha256(best_excerpt_text.encode("utf-8")).hexdigest()[:16]
        if best_excerpt_text
        else None
    )
    return {
        "retrieval_status": "passed",
        "version_status": version_status,
        "location_status": best_loc_status,
        "excerpt_status": best_exc_status,
        "claim_status": claim_status,
        "doc_hit": True,
        "version_evaluated": version_status in {"passed", "failed"},
        "version_hit": version_status == "passed",
        "page_evaluated": exp_page is not None and page_hit is not None,
        "page_hit": page_hit,
        "section_evaluated": bool(exp_section or exp_sheet or exp_cell) and section_hit is not None,
        "section_hit": section_hit,
        "location_evaluated": best_loc_status in {"passed", "failed"},
        "location_hit": best_loc_status == "passed",
        "excerpt_evaluated": best_exc_status in {"passed", "failed"},
        "excerpt_verified": best_exc_status == "passed",
        "claim_evaluated": claim_status in {"passed", "failed"},
        "claim_verified": claim_status == "passed" if answer_text is not None else None,
        "claim_details": claim_details,
        "matched_doc_id": p_doc_id,
        "matched_version_id": hit_ver_id,
        "matched_page": matched_page,
        "matched_section": matched_section,
        "excerpt_sha256": excerpt_hash,
        "excerpt_char_len": len(best_excerpt_text),
        "verified_evidence_entries": verified_evidence_entries,
        "reasons": reasons,
    }


def summarize_grounding_criteria(records: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """5 ayrı ölçüt için `passed`, `failed`, `unverifiable` sayılarını ve kendi paydalarını ayrı ayrı hesaplar."""
    criteria_keys = (
        ("retrieval_hit", "retrieval_status"),
        ("version_accuracy", "version_status"),
        ("location_accuracy", "location_status"),
        ("location_excerpt_grounding", "excerpt_status"),
        ("claim_support", "claim_status"),
    )
    total_items = len(records)
    summary: dict[str, dict[str, Any]] = {}
    for crit_name, field_key in criteria_keys:
        passed = 0
        failed = 0
        unverifiable = 0
        for rec in records:
            g = rec.get("grounding") if isinstance(rec.get("grounding"), dict) else rec
            st = str(g.get(field_key) or "unverifiable")
            if st == "passed":
                passed += 1
            elif st == "failed":
                failed += 1
            else:
                unverifiable += 1
        denom = passed + failed
        summary[crit_name] = {
            "passed": passed,
            "failed": failed,
            "unverifiable": unverifiable,
            "verifiable_denominator": denom,
            "total_items": total_items,
            "accuracy_on_verifiable": round(passed / denom, 4) if denom > 0 else None,
        }
    return summary


# ==============================================================================
# 011 · Yanıt Çekimserliği, Alt Hedef / Olay Türü Kanıt Doğrulama & Atıf Budama
# ==============================================================================

def _normalize_for_match(text: str) -> str:
    return _fold_tr(text or "")


_MISSING_INFO_PHRASES = (
    "yeterli kayit",
    "yeterli kanit",
    "yeterli bilgi",
    "bilinmiyor",
    "bilinmemektedir",
    "tespit edilemedi",
    "tespit edilememistir",
    "dogrulanamadi",
    "dogrulanamamistir",
    "ulasilamadi",
    "ulasilamamistir",
    "yer almiyor",
    "yer almamaktadir",
    "yer almamistir",
    "belirtilmemis",
    "belirtilmemistir",
    "bilgi yok",
    "kayit yok",
    "veri yok",
    "sonuc yok",
    "sonuc bulunamadi",
    "sonuc bulunamamistir",
    "mevcut degil",
    "eksik bilgi",
    "yanitlanamadi",
    "yanitlanamamistir",
    "bulamadim",
    "bulunamadi",
    "bulunamamistir",
    "bulunmamistir",
    "bulunmamaktadir",
    "erisim saglanamadi",
    "erisim saglanamamistir",
    "gorulmemistir",
    "gorulememistir",
    "saptanamamistir",
    "rastlanmamistir",
    "rastlanamamistir",
    "olusturulamadi",
    "olusturulamamistir",
    "zaman asimina ugradi",
    "gercek veri yok",
)

_METADATA_DATE_LINE_RE = re.compile(
    r"(?:envanter(?:e\s+giris)?|kayit|rapor|belge|duzenlenme|guncelleme|erisim(?:\s+zamani)?|son\s+degisiklik|yayin)\s*tarihi\s*[:\-]",
    re.IGNORECASE,
)
_NEGATED_FIELD_LINE_RE = re.compile(
    r"bilinmiyor|bilinmemektedir|yer\s+almiyor|yer\s+almamaktadir|yer\s+almamistir|"
    r"belirtilmemis|bulunamadi|bulunamamistir|bulunmamaktadir|bulunmamistir|"
    r"bulamadim|yoktur|mevcut\s+degil|tespit\s+edilemedi|tespit\s+edilememistir|"
    r"ulasilamadi|ulasilamamistir|dogrulanamadi|dogrulanamamistir",
    re.IGNORECASE,
)
_COMMERCE_NOISE_CUES = (
    "kartpostal",
    "hediyelik",
    "sepete ekle",
    "kargo",
    "satisi",
    "siparis",
    "urun aciklamasi",
    "magaza",
)
_OPENING_EVENT_CUES = (
    "acildi",
    "acilis",
    "acilmistir",
    "acilmasi",
    "kuruldu",
    "kurulus",
    "kurulan",
    "insa",
    "yapildi",
    "yapilmistir",
    "yapimi",
    "hizmete girdi",
    "ziyarete ac",
    "muzeye donustur",
    "yaptiril",
    "yuzyil",
    "donem",
)
_LOCATION_CUES = (
    "ilce",
    "ilcesi",
    "ilcesinde",
    "mahalle",
    "mahallesi",
    "mahallesinde",
    "sokak",
    "cadde",
    "bulvar",
    "meydan",
    "meydaninda",
    "adres",
    "adresi",
    "konum",
    "konumlan",
    "bulunur",
    "bulunan",
    "bulunmaktadir",
    "yer alir",
    "yer alan",
    "yer almaktadir",
    "sinirlari icinde",
    "merkezde",
    "merkezdedir",
    "merkezinde",
    "ili ",
    "ilinde",
    "bolgesi",
    "koy",
    "semt",
)
_TR_MAJOR_CITY_NAMES = frozenset({
    "adana", "adiyaman", "afyon", "afyonkarahisar", "agri", "aksaray", "amasya", "ankara",
    "antalya", "ardahan", "artvin", "aydin", "balikesir", "bartin", "batman", "bayburt",
    "bilecik", "bingol", "bitlis", "bolu", "burdur", "bursa", "canakkale", "cankiri",
    "corum", "denizli", "diyarbakir", "duzce", "edirne", "elazig", "erzincan", "erzurum",
    "eskisehir", "gaziantep", "giresun", "gumushane", "hakkari", "hatay", "igdir", "isparta",
    "istanbul", "izmir", "kahramanmaras", "karabuk", "karaman", "kars", "kastamonu", "kayseri",
    "kilis", "kirikkale", "kirklareli", "kirsehir", "kocaeli", "konya", "kutahya", "malatya",
    "manisa", "mardin", "mersin", "mugla", "mus", "nevsehir", "nigde", "ordu", "osmaniye",
    "rize", "sakarya", "samsun", "sanliurfa", "siirt", "sinop", "sirnak", "sivas", "tekirdag",
    "tokat", "trabzon", "tunceli", "usak", "van", "yalova", "yozgat", "zonguldak",
})
_RELATED_PLACE_SUFFIX_STEMS = (
    "kutuphane",
    "kitaplik",
    "istasyon",
    "metro",
    "tramvay",
    "durag",
    "durak",
    "marmaray",
    "otopark",
    "garaj",
    "sube",
    "kafe",
    "kafeterya",
    "restoran",
    "lokanta",
    "magaza",
    "dukkan",
    "satis",
    "kartpostal",
    "gise",
    "salon",
    "sahne",
    "tiyatro",
    "sinema",
    "park",
    "bahce",
    "sokak",
    "sokag",
    "cadde",
    "bulvar",
    "mahalle",
    "kapisi",
    "kapi",
    "kopru",
    "kavsak",
    "tunel",
    "hastane",
    "okul",
    "lise",
    "universite",
    "fakulte",
    "muze",
    "cami",
    "dernek",
    "vakif",
    "otel",
    "yurt",
    "lojman",
    "karsi",
    "yakin",
    "cevre",
    "dere",
)
_TRAILING_EXPORT_DIRECTIVE_RE = re.compile(
    r"(?:[.,;]*\s*(?:ve\s+)?(?:bunu|sonucu|sonuclari|sonuçları|cevaplari|cevapları)?\s*"
    r"(?:pdf|excel|xlsx|csv|word|docx)(?:\s+dosyas[ıi])?(?:\s+olarak)?\s+"
    r"(?:kaydet\w*|ver\w*|haz[ıi]rla\w*|[uü]ret\w*|olu[sş]tur\w*|indir\w*|[cç][ıi]kar\w*)|"
    r"\s*(?:ve\s+)?(?:bilgilerini|sonu[cç]lar[ıi]|cevaplar[ıi])?\s*alt\s+alta\s+yaz\w*|"
    r"\s*(?:ve\s+)?masa[uü]st[uü]ne\s+kaydet\w*)\.?$",
    re.IGNORECASE,
)
_TARGET_CONJUNCTION_SPLIT_RE = re.compile(
    r"\s*(?:\?+|;|\bve\b|\bayrica\b)\s*",
    re.IGNORECASE,
)
_PROPER_ENTITY_PHRASE_RE = re.compile(
    r"[A-ZÇĞİÖŞÜ][A-Za-zÇĞİÖŞÜçğıöşü0-9'’-]{1,28}(?:\s+(?:[A-ZÇĞİÖŞÜ][A-Za-zÇĞİÖŞÜçğıöşü0-9'’-]{1,28}|ve)){0,5}"
)
_GENERIC_ENTITY_SKIP = {
    "istanbul", "türkiye", "turkiye", "bizim", "şirketimiz", "sirketimiz", "kurumumuz",
    "şu", "su", "an", "bugün", "bugun", "yarın", "yarin", "dün", "dun", "saat", "kaç", "kac", "tarih", "tarihi",
    "nerede", "hangi", "yıl", "yil", "açıldı", "acildi", "nedir", "nelerdir", "kimsin", "kimsiniz",
    "yeni", "eski", "konu", "yalnız", "yalniz", "sadece", "arşiv", "arsiv", "web",
    "peki", "lütfen", "lutfen", "hakkında", "hakkinda", "genel", "bilgi", "merhaba", "selam",
    "burada", "oraya", "orada", "orasi", "yaptığımız", "yaptigimiz", "var", "mı", "mi",
    "ne", "kadar", "tutar", "yazıyor", "yaziyor", "kodlu", "teklif", "teklifimizde",
    "belgesi", "belgesinin", "raporu", "raporumuzda",
    "sen", "ben", "biz", "siz", "onlar", "bu", "iki", "uc", "dort", "bes", "üç", "dört", "beş",
    "evet", "hayır", "hayir", "ilk", "son", "diğer", "diger", "tüm", "tum", "bütün", "butun",
    "nasıl", "nasil", "neden", "niçin", "nicin", "kısa", "kisa", "uzun", "özgün", "ozgun",
    "düzelt", "duzelt", "cümledeki", "cumledeki", "yazım", "yazim", "hatasını", "hatasini",
    "ekli", "eklenen", "yuklenen", "dosya", "dosyalar", "dosyayi", "dosyalari", "dosyada",
    "dosyadaki", "belge", "belgeyi", "belgeler", "belgeleri", "incele", "ozetle", "ozet",
    "analiz", "buna", "sunu", "geçen", "gecen", "önceki", "onceki", "ay", "hafta",
    "mail", "maili", "mailini", "mailler", "eposta", "e-posta",
    "pdf", "excel", "xlsx", "csv", "word", "docx",
}
_CORP_CLAUSE_CUES = (
    "bizim",
    "sirketimiz",
    "kurumumuz",
    "istanbulzemin",
    "teklifimiz",
    "teklifimizde",
    "teklifte",
    "teklif",
    "sozlesmemiz",
    "sozlesmede",
    "hakedis",
    "raporumuz",
    "raporumuzda",
    "yaptigimiz is",
    "yaptiginiz is",
    "eski kayitlar",
    "arsivimizde",
    "arsivde",
    "tutar yaziyor",
    "ne tutar",
    "dosyamiz",
    "belgemiz",
    "personelimiz",
    "bordro",
    "dava",
    "davada",
    "davasinda",
    "davasi",
    "durusma",
    "bilirkisi",
    "bilir kisi",
    "davali",
    "davaci",
    "mahkeme",
    "tutanak",
    "sgk",
    "santiye",
    "santiyede",
    "santiyesi",
    "kapanis",
    "kapandi",
)
_INTERNAL_REF_CODE_RE = re.compile(
    r"\b[A-ZÇĞİÖŞÜ]{2,8}-\d{2,6}(?:-[A-ZÇĞİÖŞÜ0-9]+)*\b|\b[A-ZÇĞİÖŞÜ]{2,8}-[A-ZÇĞİÖŞÜ]{2,10}-\d{1,6}\b"
)


def _strip_markdown_sources_footer(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(
        r"\n+---\s*\n+###\s*Dayanak Kaynaklar\b[\s\S]*$",
        "",
        str(text),
        flags=re.IGNORECASE,
    )
    return cleaned.strip()


_NO_ISSUE_FINDING_RE = re.compile(
    r"\b(?:(?:formul|hesap|hesaplama|mantik|yazim|sozdizimi|veri|toplam|bakiye|islem|baglanti)\s+)?"
    r"(?:hata(?:si|lar(?:i)?|ya|lara)?|sorun(?:u|lar(?:i)?|a|lara)?|"
    r"problem(?:i|ler(?:i)?|e|lere)?|uyumsuzluk(?:u|lar(?:i)?|a|lara)?|uyumsuzlugu|"
    r"uygunsuzluk(?:u|lar(?:i)?|a|lara)?|uygunsuzlugu|"
    r"tutarsizlik(?:i|lar(?:i)?|a|lara)?|tutarsizligi|"
    r"celiski(?:si|ler(?:i)?|ye|lere)?|bozukluk(?:u|lar(?:i)?|a|lara)?|bozuklugu|"
    r"yanlislik(?:i|lar(?:i)?|a|lara)?|yanlisligi|"
    r"eksiklik(?:i|ler(?:i)?|e|lere)?|eksikligi|aksaklik(?:i|lar(?:i)?|a|lara)?|aksakligi)\s+"
    r"(?:bulunmamaktadir|bulunmamistir|bulunmuyor|bulunamamistir|bulunamadi|"
    r"tespit\s+edilmemistir|tespit\s+edilmedi|"
    r"gorulmemistir|gorulmedi|gorulememistir|gorulemedi|"
    r"rastlanmamistir|rastlanmadi|rastlanamamistir|rastlanamadi|"
    r"saptanmamistir|saptanmadi|mevcut\s+degil(?:dir)?|yoktur|yok)\b"
)


def _sentence_indicates_missing_info(sent_norm: str) -> bool:
    if not sent_norm:
        return False
    cleaned = _NO_ISSUE_FINDING_RE.sub(" ", sent_norm)
    return any(phrase in cleaned for phrase in _MISSING_INFO_PHRASES)


def answer_indicates_missing_info(text: str) -> bool:
    """Yanıt metninin bütünüyle çekimser / 'bilgi bulunamadı' sonucu verip vermediğini saptar."""
    body = _strip_markdown_sources_footer(text or "")
    if not body:
        return True
    norm_full = _normalize_for_match(body)
    if not norm_full:
        return True

    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?\n])\s+|\n+", body)
        if len(s.strip()) >= 8
    ]
    if not sentences:
        return _sentence_indicates_missing_info(norm_full)

    missing_sents = 0
    positive_sents = 0
    for sent in sentences:
        s_norm = _normalize_for_match(sent)
        if not s_norm:
            continue
        if s_norm.startswith(("aranan yerler", "ipucu", "dayanak kaynak")):
            continue
        if _sentence_indicates_missing_info(s_norm):
            missing_sents += 1
        elif len(re.findall(r"[a-z0-9]{3,}", s_norm)) >= 3:
            positive_sents += 1

    if missing_sents == 0:
        return False
    if positive_sents == 0:
        return True
    # Model tek bir varlık hakkında önce meta/bahane yazıp sonra "yeterli kayıt bulamadım" dediyse çekimserdir
    return missing_sents >= positive_sents


def _extract_clean_web_title(raw_title: str) -> str:
    txt = str(raw_title or "").strip()
    if not txt:
        return ""
    return re.split(r"\s+[—–|-]\s+", txt, maxsplit=1)[0].strip()


def _web_entity_target_phrases(entity_tokens: list[str]) -> list[list[str]]:
    phrases: list[list[str]] = []
    if entity_tokens:
        phrases.append(list(entity_tokens))
    if len(entity_tokens) >= 4 and entity_tokens[0] in _TR_MAJOR_CITY_NAMES:
        phrases.append(list(entity_tokens[1:]))
    return phrases


def _has_contiguous_phrase_match(
    text_fold: str,
    phrase_toks: list[str],
    allowed_toks: set[str],
    *,
    allow_derived_suffix: bool,
) -> bool:
    if not text_fold or not phrase_toks:
        return False
    pat = re.compile(
        r"\b"
        + r"[\s\-]+".join(re.escape(t) for t in phrase_toks)
        + r"(?:['’]?[a-z]{1,4})?\b"
    )
    for m in pat.finditer(text_fold):
        if allow_derived_suffix:
            return True
        tail = text_fold[m.end():]
        m_next = re.match(r"^\s+([a-z0-9]+)", tail)
        if m_next:
            nxt_w = m_next.group(1)
            if nxt_w not in allowed_toks and any(nxt_w.startswith(st) for st in _RELATED_PLACE_SUFFIX_STEMS):
                continue
        return True
    return False


def _has_city_conflict(clean_title: str, context_norm: str, entity_tokens: list[str]) -> bool:
    if not clean_title or not context_norm:
        return False
    ctx_cities = set(re.findall(r"[a-z]+", context_norm)) & _TR_MAJOR_CITY_NAMES
    if not ctx_cities:
        return False
    ent_set = set(entity_tokens)
    for paren_inner in re.findall(r"\(([^)]+)\)", clean_title):
        p_toks = set(re.findall(r"[a-z]+", _normalize_for_match(paren_inner)))
        p_cities = (p_toks & _TR_MAJOR_CITY_NAMES) - ent_set
        if p_cities and not (p_cities & ctx_cities):
            return True
    return False


def _analyze_web_entity_evidence(
    ev: dict[str, Any],
    entity_tokens: list[str],
    *,
    context_norm: str = "",
) -> dict[str, bool]:
    clean_title = _extract_clean_web_title(str(ev.get("file_name") or ""))
    if _has_city_conflict(clean_title, context_norm, entity_tokens):
        return {"matches": False, "title_direct": False, "derived_title": False, "city_conflict": True}

    phrases = _web_entity_target_phrases(entity_tokens)
    allowed_toks = set(entity_tokens)
    title_no_parens = re.sub(r"\([^)]*\)", " ", clean_title)
    title_fold = _normalize_for_match(title_no_parens)

    title_any = any(
        _has_contiguous_phrase_match(title_fold, ph, allowed_toks, allow_derived_suffix=True)
        for ph in phrases
    )
    title_direct = any(
        _has_contiguous_phrase_match(title_fold, ph, allowed_toks, allow_derived_suffix=False)
        for ph in phrases
    )
    derived_title = bool(title_any and not title_direct)
    if derived_title:
        return {"matches": False, "title_direct": False, "derived_title": True, "city_conflict": False}
    if title_direct:
        return {"matches": True, "title_direct": True, "derived_title": False, "city_conflict": False}

    pos_lines = _positive_lines_for_evidence(str(ev.get("text") or ""))
    body_direct = any(
        _has_contiguous_phrase_match(_normalize_for_match(ln), ph, allowed_toks, allow_derived_suffix=False)
        for ln in pos_lines
        for ph in phrases
    )
    return {"matches": body_direct, "title_direct": False, "derived_title": False, "city_conflict": False}


def _evidence_matches_entity(
    ev: dict[str, Any],
    entity_tokens: list[str],
    *,
    context_norm: str = "",
) -> bool:
    if not entity_tokens:
        return True
    if str(ev.get("source_type") or "") == "web" and len(entity_tokens) >= 2:
        return _analyze_web_entity_evidence(ev, entity_tokens, context_norm=context_norm)["matches"]
    blob = _normalize_for_match(
        f"{ev.get('file_name') or ''} {ev.get('file_path') or ''} {ev.get('section_id') or ''} {ev.get('text') or ''}"
    )
    matched = 0
    for tok in entity_tokens:
        if tok in blob or (len(tok) >= 6 and tok[:5] in blob):
            matched += 1
    if len(entity_tokens) == 1:
        return matched == 1
    return matched >= max(2, len(entity_tokens) - 1)


def _positive_lines_for_evidence(text: str) -> list[str]:
    out: list[str] = []
    for raw_ln in str(text or "").replace("\r\n", "\n").splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        for sub_ln in re.split(r"(?<=[.!?])\s+", ln):
            s = sub_ln.strip()
            if not s:
                continue
            s_norm = _normalize_for_match(s)
            if _METADATA_DATE_LINE_RE.search(s_norm):
                continue
            if _NEGATED_FIELD_LINE_RE.search(s_norm):
                continue
            out.append(s)
    return out


def _line_is_about_derived_subfacility(line_fold: str, entity_tokens: list[str]) -> bool:
    if not line_fold or len(entity_tokens) < 2:
        return False
    phrases = _web_entity_target_phrases(entity_tokens)
    allowed_toks = set(entity_tokens)
    any_hit = any(_has_contiguous_phrase_match(line_fold, ph, allowed_toks, allow_derived_suffix=True) for ph in phrases)
    standalone_hit = any(_has_contiguous_phrase_match(line_fold, ph, allowed_toks, allow_derived_suffix=False) for ph in phrases)
    return bool(any_hit and not standalone_hit)


def _evidence_supports_opening_year(
    ev: dict[str, Any],
    entity_tokens: Optional[list[str]] = None,
    *,
    context_norm: str = "",
) -> bool:
    pos_lines = _positive_lines_for_evidence(str(ev.get("text") or ""))
    if not pos_lines:
        return False
    if str(ev.get("source_type") or "") == "web" and entity_tokens and len(entity_tokens) >= 2:
        info = _analyze_web_entity_evidence(ev, entity_tokens, context_norm=context_norm)
        if not info["matches"]:
            return False
        if not info["title_direct"]:
            phrases = _web_entity_target_phrases(entity_tokens)
            allowed_toks = set(entity_tokens)
            for ln in pos_lines:
                ln_f = _normalize_for_match(ln)
                if not any(_has_contiguous_phrase_match(ln_f, ph, allowed_toks, allow_derived_suffix=False) for ph in phrases):
                    continue
                if re.search(r"\b(?:1[0-9]{3}|20[0-2][0-9])\b|\b\d{1,2}\.\s*yuzyil\b", ln_f) and any(
                    cue in ln_f for cue in _OPENING_EVENT_CUES
                ):
                    return True
            return False
    pos_blob = _normalize_for_match(" ".join(pos_lines))
    has_year = bool(re.search(r"\b(?:1[0-9]{3}|20[0-2][0-9])\b|\b\d{1,2}\.\s*yuzyil\b", pos_blob))
    has_event = any(cue in pos_blob for cue in _OPENING_EVENT_CUES)
    return has_year and has_event


def _evidence_supports_location(
    ev: dict[str, Any],
    entity_tokens: list[str],
    *,
    context_norm: str = "",
) -> bool:
    pos_lines = _positive_lines_for_evidence(str(ev.get("text") or ""))
    if not pos_lines:
        return False

    if str(ev.get("source_type") or "") == "web" and len(entity_tokens) >= 2:
        info = _analyze_web_entity_evidence(ev, entity_tokens, context_norm=context_norm)
        if not info["matches"]:
            return False
        phrases = _web_entity_target_phrases(entity_tokens)
        allowed_toks = set(entity_tokens)
        if info["title_direct"]:
            non_derived_lines = [
                ln for ln in pos_lines
                if not _line_is_about_derived_subfacility(_normalize_for_match(ln), entity_tokens)
            ]
            if not non_derived_lines:
                return False
            pos_blob = _normalize_for_match(" ".join(non_derived_lines))
            if any(c in pos_blob for c in _COMMERCE_NOISE_CUES):
                return False
            if any(cue in pos_blob for cue in _LOCATION_CUES):
                return True
            return bool(len(entity_tokens) >= 3 and all(t in pos_blob for t in entity_tokens))

        # Başlık başka bir konuysa, konum ifadesi hedef varlığın geçtiği olumlu cümlede bulunmalı
        for ln in pos_lines:
            ln_f = _normalize_for_match(ln)
            if any(c in ln_f for c in _COMMERCE_NOISE_CUES):
                continue
            if not any(_has_contiguous_phrase_match(ln_f, ph, allowed_toks, allow_derived_suffix=False) for ph in phrases):
                continue
            if any(cue in ln_f for cue in _LOCATION_CUES):
                return True
        return False

    pos_blob = _normalize_for_match(" ".join(pos_lines))
    has_loc = any(cue in pos_blob for cue in _LOCATION_CUES)
    if has_loc:
        return True
    # Niteleyici şehir/ilçe adı metnin kendisinde konum ifadesi olmadan geçiyor ve yalnız ürün/satış sayfası ise reddet!
    is_commerce = any(c in pos_blob for c in _COMMERCE_NOISE_CUES)
    if is_commerce:
        return False
    return bool(len(entity_tokens) >= 3 and all(t in pos_blob for t in entity_tokens))


_NON_PLACE_CLAIM_WORDS = frozenset({
    "turkiye", "avrupa", "asya", "anadolu", "trakya",
    "ocak", "subat", "mart", "nisan", "mayis", "haziran",
    "temmuz", "agustos", "eylul", "ekim", "kasim", "aralik",
    "pazartesi", "sali", "carsamba", "persembe", "cuma", "cumartesi", "pazar",
    "vikipedi", "wikipedia", "google", "arsiv", "kaynak", "belge", "dosya",
    "rapor", "web", "internet", "sistem", "harita", "liste", "tablo",
    "cumhuriyet", "osmanli", "bura", "ora", "sura", "burada", "orada", "surada",
    "hatta", "genel", "genelde", "aslin", "aslinda", "esas", "esasen", "bas", "basta",
    "orta", "ortada", "sonuc", "sonucta", "hakkin", "hakkinda", "konu", "konusunda",
    "tarih", "tarihte", "donem", "donemde", "gunumuz", "gunumuzde", "ilk", "son",
    "ilgili", "ayni", "farkli", "baska", "hangi", "diger", "ozel", "resmi", "turistik",
    "tarihi", "yerel", "bu", "su", "bir", "her", "tum", "butun", "yeni", "eski",
    "buyuk", "kucuk", "dogu", "bati", "kuzey", "guney", "ana", "cevre", "karsi",
    "yakin", "uzak", "adi", "gecen", "belirtilen", "kendi", "yalniz", "sadece",
    "bugun", "yarin", "dun", "simdi", "europe", "time", "utc",
    "ilce", "ilcesi", "ilcesinde", "mahalle", "mahallesi", "mahallesinde",
    "meydan", "meydani", "meydaninda", "cadde", "caddesi", "caddesinde",
    "sokak", "sokagi", "sokaginda", "bulvar", "bulvari", "bulvarinda",
    "semt", "semti", "semtinde", "belde", "beldesi", "koy", "koyu",
    "il", "ili", "ilinde", "merkezi", "bakanlik", "bakanligi", "mudurluk", "mudurlugu",
    "ancak", "fakat", "lakin", "ayrica", "bunun", "bununla", "buna", "bundan",
    "boylece", "dolayisiyla", "mevcut", "guncel", "verilen", "eldeki", "yapilan",
    "bilinen", "bulunan", "yer", "alan", "konumlanan", "yukaridaki", "asagidaki",
    "tabloda", "tabloya", "kaynaga", "kaynakta", "kaynaklara", "kurum", "kurumu",
    "kultur", "sanat", "turizm", "muze", "muzesi", "galeri", "galerisi",
    "tiyatro", "cami", "camii", "saray", "sarayi", "kule", "kulesi", "park", "parki",
    "saat", "saati", "mekan", "mekani", "yerleske", "yerleskesi", "tesis", "tesisi",
    "bina", "binasi", "yapi", "yapisi", "salon", "salonu", "konser", "sergi",
    "etkinlik", "bilgi", "detay", "deger", "yanit", "cevap", "soru", "vakfi", "dernegi",
    "onemli", "guzel", "bilinmiyor", "bilinmemektedir", "belirtilmemis", "belirtilmemistir",
    "bulunamadi", "bulamadim", "yok", "yoktur", "degil", "tespit", "edilemedi",
    "dogrulanamadi", "verilmemis", "verilmemistir", "bos", "eksik", "belirsiz",
    "konum", "konumu", "adres", "adresi", "mevki", "mevkii", "bolge", "bolgesi",
    "almaktadir", "alir", "aliyor", "bulunur", "bulunmaktadir", "bulunuyor",
    "konumlanir", "konumlanmistir", "konumlanmaktadir", "verir", "vermektedir",
    "olup", "olan", "olarak", "merkezidir", "alanidir", "yapisidir", "binasidir",
    "kurulmustur", "acilmistir", "hizmet", "sunmaktadir", "ait", "aittir",
    "ortalama", "toplam", "minimum", "maksimum", "darbe", "sayisi", "seviyesi",
    "degeri", "miktari", "tutari", "orani", "ozet", "aciklama", "not",
    "arama", "aramasi", "sonucu", "sonuclari", "araci", "web", "arsiv",
})

_LOCATION_TRANSIT_OR_COMPARISON_RE = re.compile(
    r"\b(?:uzaklik\w*|mesafe\w*|dakika|vapur\w*|otobus\w*|metro\w*|tramvay\w*|ulasim\w*|bagimsiz|haric\w*|yerine|disinda|alternatif|karsilastir\w*)\b",
    re.IGNORECASE,
)

_OTHER_SUBJECT_INSTITUTION_RE = re.compile(
    r"\b[a-z0-9]{3,}\s+(?:belediye\w*|sube\w*|kutuphane\w*|tiyatro\w*|sahne\w*|salon\w*|istasyon\w*|durag\w*|durak\w*|universite\w*|hastane\w*|otel\w*|lokanta\w*|restoran\w*|magaza\w*)\b",
    re.IGNORECASE,
)

_ADMIN_MODIFIER_RAW_RE = re.compile(
    r"([A-Za-zÇĞİÖŞÜçğıöşü]{3,})(?:['’][A-Za-zÇĞİÖŞÜçğıöşü]{1,4})?\s+"
    r"(?:ilçe\w*|ilce\w*|mahalle\w*|semt\w*|cadde\w*|bulvar\w*|meydan\w*|soka[ğg]\w*|sokak\w*|belde\w*|köy[üu]\w*|koy[üu]\w*|ili|ilinde|ilindeki|ilindedir)\b",
    re.IGNORECASE,
)

_LOCATION_LABEL_VALUE_RAW_RE = re.compile(
    r"\b(?:il[çc]e(?:si|de|dir)?|konumu?|adresi?|yer(?:i|le[sş]imi)?|mahallesi?|semti?|b[öo]lgesi?|mevkii?|ili?)\s*"
    r"[:=\-—–]\s*([^\n|;]+)",
    re.IGNORECASE,
)

_SEPARATED_PROPER_PLACE_RAW_RE = re.compile(
    r"[:=\-—–(/,|]\s*([A-ZÇĞİÖŞÜ][a-zçğıöşü]{2,})(?:['’][A-Za-zÇĞİÖŞÜçğıöşü]{1,5})?"
)

_CITY_GENITIVE_DISTRICT_RAW_RE = re.compile(
    r"([A-ZÇĞİÖŞÜ][a-zçğıöşü]{2,})['’](?:n[ıiuü]n|[ıiuü]n)\s+([A-ZÇĞİÖŞÜ][a-zçğıöşü]{2,})"
)

_APOSTROPHE_LOCATIVE_RAW_RE = re.compile(
    r"([A-ZÇĞİÖŞÜ][a-zçğıöşü]{2,})\s*['’]\s*n?[dt][ae](?:ki)?(?:d[ıiuü]r)?\b"
)

_PLAIN_LOCATIVE_RAW_RE = re.compile(
    r"([A-ZÇĞİÖŞÜ][a-zçğıöşü]{3,}?)(?:ndad[ıi]r|nded[iı]r|dad[ıi]r|ded[iı]r|tad[ıi]r|ted[iı]r|ndaki|ndeki|daki|deki|taki|teki|nda|nde|da|de|ta|te)\b"
)

_LOCATION_LABEL_WORDS = frozenset({
    "konum", "konumu", "ilce", "ilcesi", "il", "ili", "adres", "adresi",
    "yer", "yeri", "mahalle", "mahallesi", "semt", "semti", "bolge", "bolgesi",
    "mevki", "mevkii",
})

_TURKISH_SOFTENING_REV = {
    "b": "p",
    "c": "c",
    "d": "t",
    "g": "k",
    "ğ": "k",
}


def _line_is_disambiguation_list(ln_f: str, entity_tokens: list[str], ctx_cities: set[str]) -> bool:
    if not ln_f:
        return False
    if "anlamlarina gelebilir" in ln_f or "anlam ayrimi" in ln_f:
        return True
    toks = set(re.findall(r"[a-z]+", ln_f))
    other_cities = (toks & _TR_MAJOR_CITY_NAMES) - ctx_cities - set(entity_tokens)
    if len(other_cities) >= 2 and not (toks & ctx_cities):
        return True
    if entity_tokens and len(entity_tokens) >= 2:
        ph_pat = r"\b" + r"[\s\-]+".join(re.escape(t) for t in entity_tokens) + r"\b"
        if len(re.findall(ph_pat, ln_f)) >= 3:
            return True
    return False


def _extract_supporting_location_lines(
    ev: dict[str, Any],
    entity_tokens: list[str],
    *,
    context_norm: str = "",
) -> list[str]:
    """Hedef varlığın konumunu doğrudan destekleyen pozitif kanıt satırlarını döndürür.

    İlişkili alt birim, ticari gürültü, anlam ayrımı listesi veya metnin başka yerindeki alakasız konum adlarını ayırır.
    """
    pos_lines = _positive_lines_for_evidence(str(ev.get("text") or ""))
    if not pos_lines:
        return []

    ctx_cities = set(re.findall(r"[a-z]+", context_norm or "")) & _TR_MAJOR_CITY_NAMES
    filtered_lines: list[str] = []
    for ln in pos_lines:
        ln_f = _normalize_for_match(ln)
        if any(c in ln_f for c in _COMMERCE_NOISE_CUES):
            continue
        if len(entity_tokens) >= 2 and _line_is_about_derived_subfacility(ln_f, entity_tokens):
            continue
        if _line_is_disambiguation_list(ln_f, entity_tokens, ctx_cities):
            continue
        filtered_lines.append(ln)
    if not filtered_lines:
        return []

    phrases = _web_entity_target_phrases(entity_tokens)
    allowed_toks = set(entity_tokens)

    if str(ev.get("source_type") or "") == "web" and len(entity_tokens) >= 2:
        info = _analyze_web_entity_evidence(ev, entity_tokens, context_norm=context_norm)
        if not info["matches"]:
            return []
        if info["title_direct"]:
            direct_ent_loc: list[str] = []
            direct_title_loc: list[str] = []
            for ln in filtered_lines:
                ln_f = _normalize_for_match(ln)
                if not any(cue in ln_f for cue in _LOCATION_CUES):
                    continue
                if _LOCATION_TRANSIT_OR_COMPARISON_RE.search(ln_f):
                    continue
                has_ent = any(
                    _has_contiguous_phrase_match(ln_f, ph, allowed_toks, allow_derived_suffix=False)
                    for ph in phrases
                )
                if has_ent:
                    direct_ent_loc.append(ln)
                elif not _OTHER_SUBJECT_INSTITUTION_RE.search(ln_f):
                    direct_title_loc.append(ln)
            combined = direct_ent_loc + [ln for ln in direct_title_loc if ln not in direct_ent_loc]
            if combined:
                return combined
            if len(entity_tokens) >= 3:
                return [
                    ln for ln in filtered_lines
                    if all(t in _normalize_for_match(ln) for t in entity_tokens)
                    and any(cue in _normalize_for_match(ln) for cue in _LOCATION_CUES)
                ]
            return []

        matched_body_loc: list[str] = []
        for ln in filtered_lines:
            ln_f = _normalize_for_match(ln)
            if not any(_has_contiguous_phrase_match(ln_f, ph, allowed_toks, allow_derived_suffix=False) for ph in phrases):
                continue
            if any(cue in ln_f for cue in _LOCATION_CUES) and not _LOCATION_TRANSIT_OR_COMPARISON_RE.search(ln_f):
                matched_body_loc.append(ln)
        return matched_body_loc

    loc_lines = [
        ln for ln in filtered_lines
        if any(cue in _normalize_for_match(ln) for cue in _LOCATION_CUES)
        and not _LOCATION_TRANSIT_OR_COMPARISON_RE.search(_normalize_for_match(ln))
    ]
    if loc_lines:
        if entity_tokens:
            ent_loc = [
                ln for ln in loc_lines
                if all(t in _normalize_for_match(ln) for t in entity_tokens)
            ]
            if ent_loc:
                return ent_loc
        return loc_lines
    if len(entity_tokens) >= 3:
        return [
            ln for ln in filtered_lines
            if all(t in _normalize_for_match(ln) for t in entity_tokens)
        ]
    return []


def _isolate_entity_location_clauses(sent: str, entity_tokens: list[str]) -> str:
    """Tek cümlede saat gibi yardımcı hedef ifadeleri varsa yalnızca varlığa ait bölümleri bırakır."""
    parts = [p.strip() for p in re.split(r";|\bolup\b|\bve\b(?=\s+[A-ZÇĞİÖŞÜ])|\bayrıca\b", sent, flags=re.IGNORECASE) if p.strip()]
    if len(parts) <= 1:
        return sent
    kept: list[str] = []
    for part in parts:
        p_fold = _normalize_for_match(part)
        has_clock = bool(re.search(r"\b\d{1,2}[:.]\d{2}\b|\bsaat\b", p_fold))
        has_ent = bool(entity_tokens and any(t in p_fold or (len(t) >= 6 and t[:5] in p_fold) for t in entity_tokens))
        if has_clock and not has_ent:
            continue
        kept.append(part)
    return " ".join(kept) if kept else sent


def _mask_entity_phrase_in_sentence(sent: str, entity_tokens: list[str]) -> str:
    if not sent or not entity_tokens:
        return sent
    out = sent
    for ph in _web_entity_target_phrases(entity_tokens):
        if len(ph) < 2:
            continue
        pat_parts: list[str] = []
        for tok in ph:
            tr_ch = tok.replace("i", "[iİıI]").replace("c", "[cçCÇ]").replace("g", "[gğGĞ]").replace("o", "[oöOÖ]").replace("s", "[sşSŞ]").replace("u", "[uüUÜ]")
            pat_parts.append(tr_ch)
        rx = re.compile(
            r"\b" + r"[\s\-]+".join(pat_parts) + r"(?:['’]?[A-Za-zÇĞİÖŞÜçğıöşü]{1,5})?\b",
            re.IGNORECASE,
        )
        out = rx.sub(" ", out)
    return re.sub(r"\s{2,}", " ", out).strip()


def _extract_answer_location_claims(
    sent: str,
    entity_tokens: list[str],
    *,
    is_loc_labeled: bool = False,
) -> list[tuple[str, str]]:
    """Yanıt cümlesi, etiket/değer ifadesi veya tablo hücresinde ileri sürülen ilçe/semt/yer adlarını çıkarır."""
    scoped = _isolate_entity_location_clauses(sent, entity_tokens)
    masked = _mask_entity_phrase_in_sentence(scoped, entity_tokens)
    if not masked:
        return []
    masked_plain = re.sub(r"[*_`]", "", masked).strip()
    masked_plain = re.sub(
        r"\(\s*(?:Kaynak(?:lar)?|Source)\s*:[^)]*\)|\[\s*(?:Kaynak(?:lar)?|Source)\s*:[^]]*]",
        " ",
        masked_plain,
        flags=re.IGNORECASE,
    ).strip()
    ent_set = set(entity_tokens)
    scoped_fold = _normalize_for_match(masked_plain)
    has_loc_context = is_loc_labeled or any(cue in scoped_fold for cue in _LOCATION_CUES) or bool(
        re.search(r"\b(?:yer\s+al\w*|bulun\w*|konum\w*|adres\w*|il[cç]e\w*)\b", scoped_fold)
    )

    claims: list[tuple[str, str]] = []
    seen_fold: set[str] = set()

    def _add_claim(raw_word: str, tail_text: str = "") -> None:
        w = raw_word.strip(".,;:!?\"'()[]*—–- ")
        if not w:
            return
        w_fold = _normalize_for_match(w)
        if len(w_fold) < 3 or w_fold in _NON_PLACE_CLAIM_WORDS or w_fold in ent_set:
            return
        if tail_text and re.match(r"^\s*(?:degil|değil|yerine|haric|hariç)\b", tail_text, re.IGNORECASE):
            return
        if w_fold not in seen_fold:
            seen_fold.add(w_fold)
            claims.append((w, w_fold))

    def _strip_tr_apostrophe_suffix(raw_txt: str) -> str:
        return re.sub(
            r"([A-Za-zÇĞİÖŞÜçğıöşü]{3,})['’][A-Za-zÇĞİÖŞÜçğıöşü]{1,6}\b",
            r"\1",
            raw_txt,
        )

    for m in _ADMIN_MODIFIER_RAW_RE.finditer(masked_plain):
        _add_claim(m.group(1), masked_plain[m.end():])

    for m in _LOCATION_LABEL_VALUE_RAW_RE.finditer(masked_plain):
        val_raw = _strip_tr_apostrophe_suffix(m.group(1).strip())
        val_tokens = list(re.finditer(r"[A-Za-zÇĞİÖŞÜçğıöşü]{3,}", val_raw))
        non_skip_cnt = sum(
            1 for tm in val_tokens
            if _normalize_for_match(tm.group(0)) not in _NON_PLACE_CLAIM_WORDS
        )
        short_val = non_skip_cnt <= 3
        for tm in val_tokens:
            tok_txt = tm.group(0)
            if short_val or tok_txt[0].isupper():
                _add_claim(tok_txt, val_raw[tm.end():])

    for m in _CITY_GENITIVE_DISTRICT_RAW_RE.finditer(masked_plain):
        _add_claim(m.group(1), masked_plain[m.end():])
        _add_claim(m.group(2), masked_plain[m.end():])

    for m in _APOSTROPHE_LOCATIVE_RAW_RE.finditer(masked_plain):
        _add_claim(m.group(1), masked_plain[m.end():])

    if has_loc_context or is_loc_labeled:
        for m in _PLAIN_LOCATIVE_RAW_RE.finditer(masked_plain):
            full_w_fold = _normalize_for_match(m.group(0))
            if full_w_fold in _NON_PLACE_CLAIM_WORDS:
                continue
            _add_claim(m.group(1), masked_plain[m.end():])

    if is_loc_labeled:
        clean_val = _strip_tr_apostrophe_suffix(masked_plain)
        for tm in re.finditer(r"[A-Za-zÇĞİÖŞÜçğıöşü]{3,}", clean_val):
            _add_claim(tm.group(0), clean_val[tm.end():])
    elif masked != scoped.strip():
        # Varlık adı çıkarıldıktan sonra ayırıcı/parantez sonrası doğrudan yazılan özel yer adı (örn. "— Kadıköy.", "(Kadıköy)")
        # Başlangıçtaki madde işareti ve iki noktadan önceki ölçüm/başlık anahtarlarını ayırma.
        sep_cand = re.sub(r"^\s*[-*•]\s+", "", masked_plain).strip()
        for m in _SEPARATED_PROPER_PLACE_RAW_RE.finditer(sep_cand):
            tail_s = sep_cand[m.end():]
            if re.match(r"^(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]+){0,4}\s*:", tail_s):
                continue
            _add_claim(m.group(1), tail_s)

    return claims


def _parse_markdown_table_blocks(text: str) -> list[dict[str, Any]]:
    lines = str(text or "").replace("\r\n", "\n").splitlines()
    blocks: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if "|" in ln and i + 1 < len(lines) and re.match(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$", lines[i + 1]):
            start = i
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                j += 1
            raw_lines = lines[start:j]
            headers = [re.sub(r"[*_`]", "", c).strip() for c in raw_lines[0].strip().strip("|").split("|")]
            data_rows: list[tuple[str, list[str]]] = []
            for r_ln in raw_lines[2:]:
                cells = [re.sub(r"[*_`]", "", c).strip() for c in r_ln.strip().strip("|").split("|")]
                data_rows.append((r_ln, cells))
            blocks.append({
                "raw_block": "\n".join(raw_lines),
                "headers": headers,
                "data_rows": data_rows,
            })
            i = j
        else:
            i += 1
    return blocks


def _extract_target_table_and_multiline_units(
    ans_body: str,
    entity_tokens: list[str],
    other_ent_tok_sets: Sequence[list[str]],
) -> tuple[list[dict[str, Any]], bool]:
    """Markdown tablo satır/hücrelerini ve çok satırlı etiket bloklarını hedef varlığa bağlar."""
    units: list[dict[str, Any]] = []
    entity_seen_in_structure = False

    def _score(txt: str, toks: list[str]) -> int:
        tf = _normalize_for_match(txt)
        return sum(1 for t in toks if t in tf or (len(t) >= 6 and t[:5] in tf)) if tf and toks else 0

    def _is_clock_text(txt: str) -> bool:
        tf = _normalize_for_match(txt)
        return bool(re.fullmatch(r"\s*\d{1,2}[:.]\d{2}(?:\s*\([^)]+\))?\s*", txt) or ("saat" in tf and re.search(r"\d{1,2}[:.]\d{2}", tf)))

    def _is_loc_label(lbl_txt: str) -> bool:
        lf = _normalize_for_match(lbl_txt)
        toks = set(re.findall(r"[a-z]+", lf))
        return bool(toks & _LOCATION_LABEL_WORDS)

    for tbl in _parse_markdown_table_blocks(ans_body):
        headers = tbl["headers"]
        data_rows = tbl["data_rows"]
        raw_block = tbl["raw_block"]

        # 1) Başlıkta hedef varlık sütunu var mı? (örn. | Alan | Atatürk Kültür Merkezi |)
        matched_col = -1
        best_col_sc = 0
        for ci, h in enumerate(headers):
            sc = _score(h, entity_tokens)
            other_sc = max((_score(h, ot) for ot in other_ent_tok_sets), default=0)
            if sc > best_col_sc and sc >= other_sc:
                best_col_sc = sc
                matched_col = ci

        if matched_col >= 0:
            entity_seen_in_structure = True
            for r_ln, cells in data_rows:
                if matched_col >= len(cells):
                    continue
                row_lbl = cells[0] if matched_col > 0 and cells else ""
                val_cell = cells[matched_col]
                if _normalize_for_match(row_lbl) in {"saat", "tarih", "zaman"} or _is_clock_text(val_cell):
                    continue
                units.append({
                    "text": val_cell,
                    "raw_line": r_ln,
                    "table_block": raw_block,
                    "is_loc_labeled": _is_loc_label(row_lbl) or len(data_rows) <= 3,
                })
            continue

        # 2) Satırlarda hedef varlık var mı?
        table_entity_rows: list[tuple[str, list[str]]] = []
        other_entity_rows_count = 0
        for r_ln, cells in data_rows:
            row_txt = " ".join(cells)
            sc = _score(row_txt, entity_tokens)
            other_sc = max((_score(row_txt, ot) for ot in other_ent_tok_sets), default=0)
            if sc > 0 and sc >= other_sc:
                table_entity_rows.append((r_ln, cells))
            elif other_sc > sc:
                other_entity_rows_count += 1

        if not table_entity_rows:
            continue
        entity_seen_in_structure = True

        # 2a) Tekil dikey anahtar-değer tablosu (| Bilgi | Değer | -> | Mekân | AKM | + | İlçe | Kadıköy |)
        _kv_non_loc_labels = {"mekan", "kurum", "yer adi", "ad", "isim", "saat", "tarih", "zaman", "baslik"}
        is_kv_two_col = len(headers) == 2 and other_entity_rows_count == 0 and (
            any(_is_loc_label(cells[0]) for _, cells in data_rows if len(cells) >= 2)
            or (
                len(table_entity_rows) == 1
                and any(_normalize_for_match(cells[0]) in _kv_non_loc_labels for _, cells in data_rows if len(cells) >= 2)
            )
        )
        if is_kv_two_col:
            for r_ln, cells in data_rows:
                if len(cells) < 2:
                    continue
                if _is_loc_label(cells[0]):
                    units.append({
                        "text": cells[1],
                        "raw_line": r_ln,
                        "table_block": raw_block,
                        "is_loc_labeled": True,
                    })
            continue

        # 2b) Yatay satır tablosu (| Saat | Mekân | İlçe | -> | 10:15 | AKM | Kadıköy |)
        for r_ln, cells in table_entity_rows:
            cand_parts: list[str] = []
            has_loc_hdr = False
            for ci, cell_val in enumerate(cells):
                hdr_txt = headers[ci] if ci < len(headers) else ""
                hdr_f = _normalize_for_match(hdr_txt)
                if hdr_f in {"saat", "tarih", "zaman"} or _is_clock_text(cell_val):
                    continue
                if not _mask_entity_phrase_in_sentence(cell_val, entity_tokens):
                    continue
                if _is_loc_label(hdr_txt):
                    has_loc_hdr = True
                    cand_parts.append(cell_val)
                elif hdr_f not in {"mekan", "kurum", "yer adi", "ad", "isim", "baslik"}:
                    cand_parts.append(cell_val)
            units.append({
                "text": " ".join(cand_parts).strip(),
                "raw_line": r_ln,
                "table_block": raw_block,
                "is_loc_labeled": has_loc_hdr or bool(cand_parts),
            })

    # 3) Çok satırlı madde / etiket bloğu: "Atatürk Kültür Merkezi:\n- İlçe: Kadıköy"
    lines = str(ans_body or "").replace("\r\n", "\n").splitlines()
    in_ent_block = False
    for ln in lines:
        s_ln = ln.strip()
        if not s_ln or "|" in s_ln:
            if not s_ln:
                in_ent_block = False
            continue
        sc = _score(s_ln, entity_tokens)
        other_sc = max((_score(s_ln, ot) for ot in other_ent_tok_sets), default=0)
        if sc > 0 and sc >= other_sc:
            in_ent_block = True
            continue
        if other_sc > sc or (_is_clock_text(s_ln) and not _is_loc_label(s_ln)):
            if other_sc > sc:
                in_ent_block = False
            continue
        if in_ent_block and _LOCATION_LABEL_VALUE_RAW_RE.search(s_ln):
            units.append({
                "text": s_ln,
                "raw_line": s_ln,
                "table_block": "",
                "is_loc_labeled": True,
            })

    return units, entity_seen_in_structure


def _claim_matches_location_lines(claim_fold: str, loc_lines: Sequence[str]) -> bool:
    if not claim_fold or not loc_lines:
        return False
    suffix_pat = (
        r"(?:['’]?(?:"
        r"ndadir|ndedir|dadir|dedir|tadir|tedir|ndaki|ndeki|daki|deki|taki|teki|"
        r"nda|nde|da|de|ta|te|nin|nun|in|un|na|ne|ya|ye|yi|yu"
        r"))?"
    )
    variants = [claim_fold]
    if len(claim_fold) >= 4 and claim_fold[-1] in {"p", "c", "t", "k"}:
        soft_map = {"p": "b", "c": "c", "t": "d", "k": "g"}
        variants.append(claim_fold[:-1] + soft_map[claim_fold[-1]])

    for ln in loc_lines:
        ln_fold = _normalize_for_match(ln)
        for v in variants:
            if re.search(rf"\b{re.escape(v)}{suffix_pat}\b", ln_fold):
                return True
    return False



def _evidence_supports_corporate_clause(
    ev: dict[str, Any],
    clause_norm: str,
    target_tokens: list[str],
    *,
    target_person: str = "",
    target_site_tokens: Sequence[str] = (),
    query_norm: str = "",
) -> bool:
    if str(ev.get("source_type") or "") not in {"archive", "attached", "email"}:
        return False
    ev_fp = str(ev.get("file_path") or ev.get("folder_path") or "")
    if target_person:
        dp = _extract_davalar_person_from_path(ev_fp)
        if dp and not _names_match_folded(target_person, dp):
            return False
    if target_site_tokens and _is_hq_address_only_site_mismatch(ev, target_site_tokens, query_norm=query_norm):
        return False
    effective_q = query_norm or clause_norm
    if _is_citation_or_evidence_domain_mismatched(
        ev,
        question=effective_q,
        target_person=target_person,
        target_site_tokens=target_site_tokens,
    ):
        return False
    if _is_short_tender_form_entry(ev) and any(
        k in clause_norm for k in ("bilirkisi", "bilir kisi", "durusma", "tutanak", "karar", "davali", "dava dosyasi")
    ):
        return False
    pos_lines = _positive_lines_for_evidence(str(ev.get("text") or ""))
    if not pos_lines:
        return False
    pos_blob = _normalize_for_match(f"{ev.get('file_name') or ''} {ev_fp} " + " ".join(pos_lines))
    if target_tokens and not all(t in pos_blob or (len(t) >= 6 and t[:5] in pos_blob) for t in target_tokens):
        return False
    if any(k in clause_norm for k in ("tutar", "fiyat", "bedel", "ucret", "maas", "kac tl")):
        return bool(re.search(r"\d+(?:[.,]\d+)?", pos_blob))
    return len(pos_blob.strip()) >= 15


def _extract_clause_entity(clause: str, *, prepared_context: Optional[Any] = None) -> tuple[str, list[str]]:
    cleaned = re.sub(r"['\"“”][^'\"“”]{1,200}['\"“”]", " ", clause.strip())
    # Sondaki soru sözcüklerini at
    cleaned = re.sub(
        r"\b(?:nerede|konumu|hangi\s+yil\s+acildi|ne\s+zaman\s+acildi|acilis\s+yili|tarihcesi|nedir|nelerdir|kactir|var\s+mi|ne\s+tutar\s+yaziyor)\b.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip(" :,-?\"'“”")
    matches = _PROPER_ENTITY_PHRASE_RE.findall(cleaned)
    best = ""
    for m in matches:
        toks = [
            _normalize_for_match(w)
            for w in re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü0-9]+", m)
            if _normalize_for_match(w) not in _GENERIC_ENTITY_SKIP and len(_normalize_for_match(w)) >= 3
        ]
        if toks and len(m.strip()) > len(best):
            best = m.strip()
    if best:
        ent_toks = [
            _normalize_for_match(w)
            for w in re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü0-9]+", best)
            if _normalize_for_match(w) not in {"ve", "ile", "icin"} and len(_normalize_for_match(w)) >= 3
        ]
        return best, ent_toks

    # Küçük harfli kişi/dava veya şantiye hedeflerini yakala
    case_ctx = _extract_case_person_and_context(clause)
    if case_ctx.get("person"):
        p_lbl = str(case_ctx["person"])
        p_toks = [_normalize_for_match(w) for w in p_lbl.split() if len(_normalize_for_match(w)) >= 2]
        return p_lbl, p_toks

    site_lbl, site_toks = _extract_target_site_info(clause, prepared_context=prepared_context)
    if site_lbl and site_toks:
        return site_lbl, list(site_toks)

    if prepared_context is not None:
        ctx_u = getattr(prepared_context, "context_used", None) or {}
        sess_sum = getattr(prepared_context, "session_summary", None) or ctx_u.get("session_summary") or {}
        ents = sess_sum.get("entities") or {}
        res_persons = list(ctx_u.get("resolved_persons") or ents.get("resolved_persons") or [])
        if res_persons:
            p_lbl = str(res_persons[0])
            p_toks = [_normalize_for_match(w) for w in p_lbl.split() if len(_normalize_for_match(w)) >= 2]
            return p_lbl, p_toks
        if ents.get("active_person"):
            p_lbl = str(ents["active_person"])
            p_toks = [_normalize_for_match(w) for w in p_lbl.split() if len(_normalize_for_match(w)) >= 2]
            return p_lbl, p_toks
        if ents.get("person_history") and _is_lawsuit_query_text(clause):
            p_lbl = str(ents["person_history"][-1].get("value") or "").strip()
            if p_lbl:
                p_toks = [_normalize_for_match(w) for w in p_lbl.split() if len(_normalize_for_match(w)) >= 2]
                return p_lbl, p_toks
    return "", []


def verify_question_grounding(
    question: str,
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    *,
    knowledge_type: str = "general",
    executed_tools: Sequence[str] = (),
    model_subgoals: Optional[Sequence[Any]] = None,
    prepared_context: Optional[Any] = None,
) -> dict[str, Any]:
    """Kullanıcı isteğindeki her hedef ve sorulan olay/alan türü için yanıt ve kanıt bütünlüğünü denetler.

    - 'bulamadım / bilinmiyor' yanıtlarını asla tam doğrulanmış saymaz.
    - Açılış yılı sorusunda envanter tarihi veya kartpostal satış sayfasını geçerli kanıt saymaz.
    - Çoklu hedef / çoklu iş turlarında (örn. saat + müze, veya iki farklı müze) eksik/cevaplanmamış hedefi görünür kılar.
    """
    raw_q = (question or "").strip()
    ans_body = _strip_markdown_sources_footer(answer or "")
    norm_ans = _normalize_for_match(ans_body)
    whole_abstained = answer_indicates_missing_info(ans_body)

    if not raw_q or not ans_body:
        return {
            "applicable": False,
            "all_verified": bool(ans_body),
            "whole_abstained": whole_abstained,
            "target_checks": [],
            "missing_targets": [],
            "unverified_targets": [],
            "warnings": [],
        }

    q_unquoted_norm = _normalize_for_match(re.sub(r"['\"“”][^'\"“”]{1,200}['\"“”]", " ", raw_q))
    has_tool_evidence = bool(evidence_entries)
    exec_tool_set = {str(t).strip().lower() for t in (executed_tools or ())}
    is_uploaded_doc_mode = bool(
        exec_tool_set & {"edit_uploaded_workbook", "edit_uploaded_word"}
    ) and not bool(
        exec_tool_set
        & {
            "search_archive",
            "read_archive_document",
            "search_archive_tables",
            "find_archive_documents",
            "web_search",
        }
    )
    is_direct_non_factual = bool(
        not has_tool_evidence
        and not (exec_tool_set & {"search_archive", "read_archive_document", "web_search", "get_current_time"})
        and any(
            cue in q_unquoted_norm
            for cue in (
                "yazim hatasi",
                "yazim yanlisi",
                "cumledeki",
                "duzelt",
                "sen kimsin",
                "kimsiniz",
                "iki paragraf",
                "ozgun yazi",
                "cevir",
            )
        )
    )
    if is_direct_non_factual:
        return {
            "applicable": False,
            "all_verified": not whole_abstained,
            "whole_abstained": whole_abstained,
            "target_checks": [],
            "missing_targets": [],
            "unverified_targets": [],
            "warnings": [],
        }

    # Dosya / alt alta yazma eklerini ayır
    trimmed_q = _TRAILING_EXPORT_DIRECTIVE_RE.sub("", raw_q).strip()
    trimmed_q = re.sub(r"^\s*(?:yeni\s+konu|baska\s+konu|farkli\s+konu|yalniz(?:ca)?\s+arsiv(?:den)?\s+bak)\s*[:\-]?\s*", "", trimmed_q, flags=re.IGNORECASE).strip()

    raw_clauses = [c.strip() for c in _TARGET_CONJUNCTION_SPLIT_RE.split(trimmed_q) if len(c.strip()) >= 4]
    if not raw_clauses:
        raw_clauses = [trimmed_q]

    target_specs: list[dict[str, Any]] = []
    last_entity_label = ""
    last_entity_tokens: list[str] = []

    for cl in raw_clauses:
        cl_norm = _normalize_for_match(cl)
        cl_unquoted_norm = _normalize_for_match(re.sub(r"['\"“”][^'\"“”]{1,200}['\"“”]", " ", cl))
        if not cl_norm:
            continue
        is_doc_date = bool(
            re.search(r"\b(?:belge\w*|tutanak\w*|dosya\w*|rapor\w*|sozlesme\w*)\b", cl_norm)
            or re.search(r"\.[a-z0-9]{2,5}\b", cl_norm)
        ) and any(k in cl_norm for k in ("tarih", "tarihi", "ne zaman"))
        is_clock = bool(
            not is_doc_date
            and (
                "saat kac" in cl_norm
                or "saati yaz" in cl_norm
                or "saatini yaz" in cl_norm
                or "bugunun tarihi" in cl_norm
                or (("su an" in cl_norm or "simdi" in cl_norm) and "saat" in cl_norm)
            )
        )
        if is_clock:
            target_specs.append({
                "kind": "clock",
                "label": "Sistem saati / tarih",
                "clause": cl,
                "clause_norm": cl_norm,
                "entity_tokens": [],
                "field": "clock",
            })
            continue

        is_mail_mode = (
            knowledge_type == "email"
            or (
                bool(exec_tool_set & {"list_inbox_emails", "search_emails", "read_email", "manage_mail_style"})
                and not bool(exec_tool_set & {"search_archive", "read_archive_document", "search_archive_tables"})
            )
        )
        is_vault_mode = (
            knowledge_type == "vault"
            or (
                "search_password_vault" in exec_tool_set
                and not bool(exec_tool_set & {"search_archive", "read_archive_document", "search_archive_tables"})
            )
        )
        if is_mail_mode or is_vault_mode or is_uploaded_doc_mode:
            continue
        codes = _INTERNAL_REF_CODE_RE.findall(cl)
        has_archive_doc_cue = any(
            a in cl_unquoted_norm
            for a in ("arsiv", "teklif", "sozlesme", "hakedis", "bordro", "personel", "rapor", "belge", "dosya", "etut")
        )
        is_explicit_web_clause = bool(
            not codes
            and not has_archive_doc_cue
            and (
                any(w in cl_unquoted_norm for w in ("internet", "web", "webden", "cevrimici", "web sitesi", "sitesi", "sitesinden", "site"))
                or any(w in q_unquoted_norm for w in ("internetten", "internet", "webden", "web sitesi", "sitesinden", "cevrimici"))
            )
        )
        _case_site_cues = (
            "dava", "davada", "davasinda", "davasi", "durusma", "bilirkisi", "bilir kisi",
            "davali", "davaci", "mahkeme", "tutanak", "sgk", "santiye", "santiyede",
            "santiyesi", "kapanis", "kapandi",
        )
        _has_case_site_cue = any(c in cl_unquoted_norm for c in _case_site_cues)
        _has_legacy_corp_cue = any(
            c in cl_unquoted_norm for c in _CORP_CLAUSE_CUES if c not in _case_site_cues
        )
        ent_lbl, ent_toks = _extract_clause_entity(cl, prepared_context=prepared_context)
        if not ent_lbl and last_entity_label and (
            any(w in cl_norm for w in ("burada", "oraya", "orada", "tarihce", "yaptigimiz", "bu yer"))
            or len(cl_norm.split()) <= 5
        ):
            ent_lbl = last_entity_label
            ent_toks = list(last_entity_tokens)
        elif ent_lbl:
            last_entity_label = ent_lbl
            last_entity_tokens = list(ent_toks)

        _case_site_active = bool(
            _has_case_site_cue
            and (
                knowledge_type != "general"
                or has_tool_evidence
                or bool(exec_tool_set & {"search_archive", "read_archive_document", "search_archive_tables", "find_archive_documents"})
                or prepared_context is not None
                or bool(ent_lbl)
                or any(k in cl_norm for k in ("dosya", "kapan", "tutanak", "karar", "listele", "ozet", "madde", "hangi"))
            )
        )
        is_corp = bool(
            not is_mail_mode
            and not is_vault_mode
            and not is_explicit_web_clause
            and (codes or _has_legacy_corp_cue or _case_site_active)
        )

        wants_opening = any(
            k in cl_norm
            for k in ("acildi", "acilis", "kurulus", "kuruldu", "tarihce", "ne zaman yapildi", "hangi yil")
        )
        _explicit_geo_loc_cues = ("konum", "hangi ilce", "hangi il", "adres", "mahalle")
        _has_explicit_geo_loc = any(k in cl_norm for k in _explicit_geo_loc_cues)
        _is_file_cell_formula_nerede = bool(
            "nerede" in cl_norm
            and not _has_explicit_geo_loc
            and (
                re.search(
                    r"\b(?:formul\w*|hucre\w*|satir\w*|sutun\w*|sayfa\w*|sekme\w*|tablo\w*|"
                    r"calisma\s+kitab\w*|workbook\w*|excel\w*|word\w*|dosya\w*|belge\w*|"
                    r"hatasi|hatalari|hata|sorun\w*|eksik\w*|bozuk\w*|kod\w*|betik\w*|script\w*)\b",
                    cl_norm,
                )
                or re.search(r"\b[a-z]{1,2}\d{1,6}(?:\s*:\s*[a-z]{1,2}\d{1,6})?\b", cl_norm)
                or re.search(r"\.(?:xls|xlsx|xlsm|csv|docx|pdf|py)\b", cl_norm)
                or bool(re.search(r"\b(?:formul\w*|hucre\w*|excel\w*|calisma\s+kitab\w*|\.(?:xls|xlsx|xlsm|docx))\b", q_unquoted_norm))
            )
        )
        wants_loc = bool(_has_explicit_geo_loc or ("nerede" in cl_norm and not _is_file_cell_formula_nerede))
        has_factual_cue = bool(
            wants_opening
            or wants_loc
            or any(k in cl_norm for k in ("kimdir", "kactir", "kac", "nedir", "nelerdir", "genel bilgi", "hakkinda", "var mi", "tarih"))
        )

        if is_corp:
            target_specs.append({
                "kind": "corporate_archive",
                "label": (codes[0] if codes else ent_lbl or cl[:48]),
                "clause": cl,
                "clause_norm": cl_norm,
                "entity_tokens": ent_toks + [_normalize_for_match(c) for c in codes],
                "field": "corporate",
            })
            continue

        _file_formula_generic_tokens = {
            "formul", "formulu", "formuller", "formulleri", "hucre", "hucresi",
            "satir", "satiri", "sutun", "sutunu", "sayfa", "sayfasi", "sayfasindaki",
            "sekme", "tablo", "tablosu", "rapor", "raporu", "raporundaki",
            "hata", "hatasi", "sorun", "calisma", "kitap", "kitabi", "kitabindaki",
            "dosya", "dosyasi", "dosyadaki", "belge", "belgesi", "belgedeki",
            "excel", "word",
        }
        _ent_is_only_file_formula_terms = bool(
            ent_toks and all(t in _file_formula_generic_tokens for t in ent_toks)
        )
        if _is_file_cell_formula_nerede and not wants_opening and (not ent_lbl or _ent_is_only_file_formula_terms):
            continue

        if (ent_lbl and (has_factual_cue or has_tool_evidence)) or wants_opening or wants_loc:
            if wants_opening and not wants_loc:
                f_kind = "opening_year"
            elif wants_loc and not wants_opening:
                f_kind = "location"
            elif wants_opening and wants_loc:
                f_kind = "location_and_opening"
            else:
                f_kind = "general_fact"
            target_specs.append({
                "kind": "factual_entity",
                "label": ent_lbl or cl[:48],
                "clause": cl,
                "clause_norm": cl_norm,
                "entity_tokens": ent_toks,
                "field": f_kind,
            })

    # Dış kanıt veya kurumsal/olgusal/saat hedefi yoksa (ör. yazım düzeltme, kimlik, PDF biçimi): kural devre dışı
    has_evidence = bool(evidence_entries)
    if not target_specs and not has_evidence:
        return {
            "applicable": False,
            "all_verified": not whole_abstained,
            "whole_abstained": whole_abstained,
            "target_checks": [],
            "missing_targets": [],
            "unverified_targets": [],
            "warnings": [],
        }

    if not target_specs and whole_abstained:
        return {
            "applicable": True,
            "all_verified": False,
            "whole_abstained": True,
            "target_checks": [{"label": "Genel soru", "verified": False, "reason": "Yanıt eksik/çekimser bilgi bildirdi."}],
            "missing_targets": ["Genel soru"],
            "unverified_targets": [],
            "warnings": ["Yanıt istenen bilgiyi doğrulayamadığını bildirdi."],
        }

    # Yanıttaki cümleleri hedef bazlı eşleştirmek için böl
    ans_sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?\n])\s+|\n+|;\s*", ans_body)
        if s.strip()
    ]
    exec_tool_set = {str(t).strip().lower() for t in (executed_tools or ())}

    target_checks: list[dict[str, Any]] = []
    missing_targets: list[str] = []
    unverified_targets: list[str] = []
    warnings: list[str] = []
    location_mismatches: list[dict[str, Any]] = []

    def _entity_tok_score(s_fold: str, toks: list[str]) -> int:
        if not s_fold or not toks:
            return 0
        return sum(1 for t in toks if t in s_fold or (len(t) >= 6 and t[:5] in s_fold))

    for spec_idx, spec in enumerate(target_specs):
        kind = spec["kind"]
        lbl = spec["label"]
        e_toks = spec["entity_tokens"]
        field = spec["field"]

        if kind == "clock":
            clock_evs = [e for e in evidence_entries if e.get("source_type") == "clock"]
            ran_clock = ("get_current_time" in exec_tool_set) or bool(clock_evs)
            has_time_in_ans = bool(re.search(r"\b\d{1,2}[:.]\d{2}\b|\b\d{2}\.\d{2}\.\d{4}\b", ans_body))
            ok_clk = ran_clock and has_time_in_ans
            reason = ""
            if not ran_clock:
                reason = "Sistem saati aracı (get_current_time) çalıştırılmadı."
            elif not has_time_in_ans:
                reason = "Yanıtta sistem saati / tarihi yer almıyor."
            target_checks.append({"label": lbl, "kind": kind, "verified": ok_clk, "reason": reason})
            if not ok_clk:
                missing_targets.append(lbl)
                warnings.append(f"Saat/tarih hedefi eksik kaldı: {reason}")
            continue

        # İlgili hedefe dair yanıt cümleleri (çok hedefli sorularda başka varlığın cümlesiyle karışmayı önle)
        other_ent_tok_sets = [
            other["entity_tokens"]
            for o_idx, other in enumerate(target_specs)
            if o_idx != spec_idx and other.get("entity_tokens")
        ]
        struct_units, struct_seen = _extract_target_table_and_multiline_units(ans_body, e_toks, other_ent_tok_sets)
        if e_toks:
            rel_ans_sents = []
            for s in ans_sentences:
                s_fold = _normalize_for_match(s)
                own_sc = _entity_tok_score(s_fold, e_toks)
                if own_sc <= 0:
                    continue
                if other_ent_tok_sets and max((_entity_tok_score(s_fold, ot) for ot in other_ent_tok_sets), default=0) > own_sc:
                    continue
                rel_ans_sents.append(s)
        else:
            rel_ans_sents = ans_sentences
        if kind == "corporate_archive":
            # Kurumsal hedefe dair cümleler varlık adını tekrar etmeyebilir ("Kurum arşivinde ... kayıt bulunamadı")
            for s in ans_sentences:
                s_n = _normalize_for_match(s)
                other_sc = max((_entity_tok_score(s_n, ot) for ot in other_ent_tok_sets), default=0) if other_ent_tok_sets else 0
                if s not in rel_ans_sents and other_sc == 0 and any(c in s_n for c in ("arsiv", "kayit", "yaptigimiz", "teklif", "dosyamiz")):
                    rel_ans_sents.append(s)

        q_ctx_norm = _normalize_for_match(raw_q)
        non_clock_evs = [ev for ev in evidence_entries if ev.get("source_type") != "clock"]
        matching_evs = [
            ev for ev in non_clock_evs
            if _evidence_matches_entity(ev, e_toks, context_norm=q_ctx_norm)
        ]
        loc_supporting_evs = [
            ev for ev in matching_evs
            if _evidence_supports_location(ev, e_toks, context_norm=q_ctx_norm)
        ]
        supported_loc_lines: list[str] = []
        best_loc_ev: Optional[dict[str, Any]] = None
        for ev in loc_supporting_evs:
            ev_lines = _extract_supporting_location_lines(ev, e_toks, context_norm=q_ctx_norm)
            if ev_lines:
                if best_loc_ev is None:
                    best_loc_ev = ev
                supported_loc_lines.extend(ev_lines)

        if not rel_ans_sents and not struct_seen and len(target_specs) >= 2:
            if field in {"location", "location_and_opening"} and supported_loc_lines:
                location_mismatches.append({
                    "label": lbl,
                    "claimed_locations": [],
                    "conflicted_sentences": [],
                    "conflicted_table_rows": [],
                    "missing_location_value": True,
                    "supported_snippet": supported_loc_lines[0],
                    "source_title": str((best_loc_ev or {}).get("file_name") or "").strip(),
                    "source_url": str((best_loc_ev or {}).get("url") or "").strip(),
                })
            target_checks.append({
                "label": lbl,
                "kind": kind,
                "verified": False,
                "reason": f"Yanıtta '{lbl}' hedefi ele alınmadı.",
            })
            missing_targets.append(lbl)
            warnings.append(f"İstenen hedef yanıtta atlandı veya yanıtlanmadı: {lbl}")
            continue

        def _is_no_additional_disclaimer_norm(s_norm: str) -> bool:
            return _sentence_indicates_missing_info(s_norm) and any(
                k in s_norm
                for k in ("baska", "haricinde", "disinda", "ek olarak", "ilave", "diger bir")
            )

        rel_ans_norm = _normalize_for_match(" ".join(rel_ans_sents)) if rel_ans_sents else norm_ans
        rel_abstained = bool(rel_ans_sents) and all(
            _sentence_indicates_missing_info(_normalize_for_match(s)) for s in rel_ans_sents
        )
        corp_has_positive = False
        corp_non_disclaimer_missing: list[str] = []
        if kind == "corporate_archive":
            corp_scope_sents = ans_sentences if len(target_specs) == 1 else rel_ans_sents
            corp_pos_sents = [
                s for s in corp_scope_sents
                if not _sentence_indicates_missing_info(_normalize_for_match(s))
            ]
            corp_has_positive = any(
                bool(_extract_significant_numbers(s)) or len(_content_tokens(s)) >= 2
                for s in corp_pos_sents
            )
            corp_non_disclaimer_missing = [
                s for s in rel_ans_sents
                if _sentence_indicates_missing_info(_normalize_for_match(s))
                and not _is_no_additional_disclaimer_norm(_normalize_for_match(s))
            ]
            if corp_has_positive and not corp_non_disclaimer_missing and not whole_abstained:
                rel_abstained = False
        if len(target_specs) >= 2 and rel_ans_sents:
            # Çok hedefli soruda bir hedefin boşluğu diğer hedefin olumlu cevabını çekimser yapmaz
            target_ans_abstained = rel_abstained
        else:
            target_ans_abstained = whole_abstained or rel_abstained
        # Eğer ilgili cümlelerde hem bilgi hem "bilinmiyor/bulunamadı" geçiyorsa ve alan sorulmuşsa kontrol et:
        if not target_ans_abstained and rel_ans_sents:
            if field == "opening_year" and any(
                _sentence_indicates_missing_info(_normalize_for_match(s))
                and any(k in _normalize_for_match(s) for k in ("acilis", "yil", "tarih", "bilgi", "kayit"))
                for s in rel_ans_sents
            ):
                target_ans_abstained = True
            elif kind == "corporate_archive" and (
                corp_non_disclaimer_missing
                or (
                    not corp_has_positive
                    and any(_sentence_indicates_missing_info(_normalize_for_match(s)) for s in rel_ans_sents)
                )
            ):
                target_ans_abstained = True

        if target_ans_abstained:
            if field in {"location", "location_and_opening"} and supported_loc_lines:
                abs_sents = [s for s in rel_ans_sents if "|" not in s]
                abs_tbl_rows = [
                    {"raw_line": u["raw_line"], "table_block": u["table_block"]}
                    for u in struct_units
                    if u.get("table_block")
                ]
                location_mismatches.append({
                    "label": lbl,
                    "claimed_locations": [],
                    "conflicted_sentences": abs_sents,
                    "conflicted_table_rows": abs_tbl_rows,
                    "missing_location_value": True,
                    "supported_snippet": supported_loc_lines[0],
                    "source_title": str((best_loc_ev or {}).get("file_name") or "").strip(),
                    "source_url": str((best_loc_ev or {}).get("url") or "").strip(),
                })
            target_checks.append({
                "label": lbl,
                "kind": kind,
                "verified": False,
                "reason": f"'{lbl}' için yanıt bilgi bulunamadığını/bilinmediğini belirtti.",
            })
            missing_targets.append(lbl)
            warnings.append(f"'{lbl}' için yeterli doğrulanabilir kayıt bulunamadı.")
            continue

        # Kanıt eşleşmesi ve olay/alan türü denetimi
        if kind == "corporate_archive":
            _ctx_case = _extract_case_person_and_context(raw_q)
            _tgt_person = _ctx_case.get("person") or ""
            if not _tgt_person and prepared_context is not None:
                _cu = getattr(prepared_context, "context_used", None) or {}
                _ss = getattr(prepared_context, "session_summary", None) or _cu.get("session_summary") or {}
                _ents = _ss.get("entities") or {}
                _rp = _cu.get("resolved_persons") or _ents.get("resolved_persons") or []
                if _rp:
                    _tgt_person = str(_rp[0])
                elif _ents.get("active_person"):
                    _tgt_person = str(_ents["active_person"])
                elif _ents.get("person_history") and _is_lawsuit_query_text(raw_q):
                    _tgt_person = str(_ents["person_history"][-1].get("value") or "")
            _, _tgt_site_toks = _extract_target_site_info(raw_q, prepared_context=prepared_context)
            corp_evs = [
                ev for ev in matching_evs
                if _evidence_supports_corporate_clause(
                    ev,
                    spec["clause_norm"],
                    e_toks,
                    target_person=_tgt_person,
                    target_site_tokens=_tgt_site_toks,
                    query_norm=q_ctx_norm,
                )
            ]
            if not corp_evs:
                target_checks.append({
                    "label": lbl,
                    "kind": kind,
                    "verified": False,
                    "reason": f"Kurum arşivinde '{lbl}' için doğrulanabilir kayıt bulunamadı.",
                })
                unverified_targets.append(lbl)
                warnings.append(f"Kurum arşivinde '{lbl}' için doğrulanabilir kayıt bulunamadı.")
            else:
                target_checks.append({"label": lbl, "kind": kind, "verified": True, "evidence_count": len(corp_evs)})
            continue

        def _record_unverified_location_claims_without_evidence() -> None:
            if field not in {"location", "location_and_opening"}:
                return
            sents_to_scan = rel_ans_sents if rel_ans_sents else (ans_sentences if len(target_specs) == 1 else [])
            bad_sents: list[str] = []
            bad_tbls: list[dict[str, str]] = []
            bad_claims: list[str] = []
            for s_chk in sents_to_scan:
                if "|" in s_chk:
                    continue
                clms = _extract_answer_location_claims(s_chk, e_toks)
                if clms:
                    if s_chk not in bad_sents:
                        bad_sents.append(s_chk)
                    for r_d, _ in clms:
                        if r_d not in bad_claims:
                            bad_claims.append(r_d)
            for u_chk in struct_units:
                u_t = str(u_chk.get("text") or "")
                u_l = str(u_chk.get("raw_line") or "")
                u_tb = str(u_chk.get("table_block") or "")
                clms = _extract_answer_location_claims(u_t, e_toks, is_loc_labeled=bool(u_chk.get("is_loc_labeled")))
                if clms:
                    if u_tb:
                        bad_tbls.append({"raw_line": u_l, "table_block": u_tb})
                    elif u_l and u_l not in bad_sents:
                        bad_sents.append(u_l)
                    for r_d, _ in clms:
                        if r_d not in bad_claims:
                            bad_claims.append(r_d)
            if bad_claims:
                location_mismatches.append({
                    "label": lbl,
                    "claimed_locations": bad_claims,
                    "conflicted_sentences": bad_sents,
                    "conflicted_table_rows": bad_tbls,
                    "missing_location_value": False,
                    "supported_snippet": "",
                    "source_title": "",
                    "source_url": "",
                })

        if not matching_evs:
            # Hiçbir kaynakta doğrudan kanıt yokken (ör. yalnızca ilişkili/farklı yer kaynağı varken) doğrulanmadı say
            _record_unverified_location_claims_without_evidence()
            has_related_only = any(
                ev.get("source_type") == "web"
                and (
                    _analyze_web_entity_evidence(ev, e_toks, context_norm=q_ctx_norm)["derived_title"]
                    or _analyze_web_entity_evidence(ev, e_toks, context_norm=q_ctx_norm)["city_conflict"]
                )
                for ev in non_clock_evs
            ) or any(
                ev.get("source_type") == "web"
                and any(t in _normalize_for_match(f"{ev.get('file_name') or ''} {ev.get('text') or ''}") for t in e_toks)
                for ev in non_clock_evs
            )
            miss_reason = (
                f"'{lbl}' için doğrudan ana kaynak kanıtı bulunamadı (yalnız ilişkili veya farklı yer kaynakları döndü)."
                if has_related_only
                else f"'{lbl}' için arşiv veya web kanıtı bulunamadı."
            )
            target_checks.append({
                "label": lbl,
                "kind": kind,
                "verified": False,
                "reason": miss_reason,
            })
            unverified_targets.append(lbl)
            warnings.append(
                f"'{lbl}' konumu/bilgisi yalnız ilişkili veya farklı yer kaynaklarından doğrulanamadı."
                if has_related_only
                else f"'{lbl}' için kaynak kanıtı doğrulanamadı."
            )
            continue

        if field == "opening_year":
            ev_ok = any(
                _evidence_supports_opening_year(ev, e_toks, context_norm=q_ctx_norm)
                for ev in matching_evs
            )
            if not ev_ok:
                target_checks.append({
                    "label": lbl,
                    "kind": kind,
                    "verified": False,
                    "reason": f"'{lbl}' için kaynaklarda açılış/kuruluş yılı olayını doğrulayan kayıt yok (yalnız meta tarih veya ilgisiz içerik mevcut).",
                })
                unverified_targets.append(lbl)
                warnings.append(f"'{lbl}' açılış/kuruluş yılı eldeki kanıtlardan doğrulanamadı.")
                continue
        elif field == "location":
            if not loc_supporting_evs:
                _record_unverified_location_claims_without_evidence()
                target_checks.append({
                    "label": lbl,
                    "kind": kind,
                    "verified": False,
                    "reason": f"'{lbl}' için konum/adres kanıtı bulunamadı.",
                })
                unverified_targets.append(lbl)
                warnings.append(f"'{lbl}' konumu eldeki kanıtlardan doğrulanamadı.")
                continue
        elif field == "location_and_opening":
            op_ok = any(
                _evidence_supports_opening_year(ev, e_toks, context_norm=q_ctx_norm)
                for ev in matching_evs
            )
            if not (loc_supporting_evs and op_ok):
                if not loc_supporting_evs:
                    _record_unverified_location_claims_without_evidence()
                target_checks.append({
                    "label": lbl,
                    "kind": kind,
                    "verified": False,
                    "reason": f"'{lbl}' için hem konum hem tarihçe/açılış kanıtı tam değil.",
                })
                unverified_targets.append(lbl)
                warnings.append(f"'{lbl}' konum veya tarihçe bilgisi kısmi.")
                continue

        # Nihai yanıttaki konum/ilçe iddialarını aynı hedefe ait kanıt pasajıyla açık olumlu eşleşmeye bağla
        if field in {"location", "location_and_opening"} and loc_supporting_evs:
            sents_to_check = rel_ans_sents if rel_ans_sents else (ans_sentences if len(target_specs) == 1 else [])
            non_table_rel_sents = [s for s in sents_to_check if "|" not in s]

            conflicted_sentences: list[str] = []
            conflicted_table_rows: list[dict[str, str]] = []
            unverified_sentences: list[str] = []
            unverified_table_rows: list[dict[str, str]] = []
            mismatched_claims: list[str] = []
            verified_loc_claims = 0

            for sent in non_table_rel_sents:
                claims = _extract_answer_location_claims(sent, e_toks)
                if not claims:
                    sent_f = _normalize_for_match(sent)
                    is_block_intro = (
                        bool(struct_units)
                        and sent.rstrip().endswith(":")
                        and not _LOCATION_LABEL_VALUE_RAW_RE.search(sent)
                        and not any(cue in sent_f for cue in _LOCATION_CUES)
                    )
                    if not is_block_intro and sent not in unverified_sentences:
                        unverified_sentences.append(sent)
                    continue
                sent_bad = False
                for raw_disp, claim_fold in claims:
                    if _claim_matches_location_lines(claim_fold, supported_loc_lines):
                        verified_loc_claims += 1
                    else:
                        sent_bad = True
                        if raw_disp not in mismatched_claims:
                            mismatched_claims.append(raw_disp)
                if sent_bad and sent not in conflicted_sentences:
                    conflicted_sentences.append(sent)

            for unit in struct_units:
                u_txt = str(unit.get("text") or "")
                u_line = str(unit.get("raw_line") or "")
                u_tbl = str(unit.get("table_block") or "")
                claims = _extract_answer_location_claims(
                    u_txt,
                    e_toks,
                    is_loc_labeled=bool(unit.get("is_loc_labeled")),
                )
                if not claims:
                    if u_tbl:
                        unverified_table_rows.append({"raw_line": u_line, "table_block": u_tbl})
                    elif u_line and u_line not in unverified_sentences:
                        unverified_sentences.append(u_line)
                    continue
                unit_bad = False
                for raw_disp, claim_fold in claims:
                    if _claim_matches_location_lines(claim_fold, supported_loc_lines):
                        verified_loc_claims += 1
                    else:
                        unit_bad = True
                        if raw_disp not in mismatched_claims:
                            mismatched_claims.append(raw_disp)
                if unit_bad:
                    if u_tbl:
                        conflicted_table_rows.append({"raw_line": u_line, "table_block": u_tbl})
                    elif u_line and u_line not in conflicted_sentences:
                        conflicted_sentences.append(u_line)

            requires_positive_location = field in {"location", "location_and_opening"}
            failed_missing_positive = requires_positive_location and verified_loc_claims == 0

            if mismatched_claims or failed_missing_positive:
                best_snippet = supported_loc_lines[0] if supported_loc_lines else ""
                src_title = str((best_loc_ev or {}).get("file_name") or "").strip()
                src_url = str((best_loc_ev or {}).get("url") or "").strip()
                if mismatched_claims:
                    bad_sents = conflicted_sentences
                    bad_tbls = conflicted_table_rows
                    mismatch_reason = (
                        f"'{lbl}' için yanıttaki konum iddiası ({', '.join(mismatched_claims)}) "
                        "aynı hedefe ait kaynak pasajı tarafından desteklenmiyor."
                    )
                else:
                    bad_sents = unverified_sentences
                    bad_tbls = unverified_table_rows
                    mismatch_reason = (
                        f"'{lbl}' için yanıtta kaynak pasajıyla doğrulanabilir bir konum/ilçe değeri yer almıyor."
                    )
                location_mismatches.append({
                    "label": lbl,
                    "claimed_locations": mismatched_claims,
                    "conflicted_sentences": bad_sents,
                    "conflicted_table_rows": bad_tbls,
                    "missing_location_value": failed_missing_positive and not mismatched_claims,
                    "supported_snippet": best_snippet,
                    "source_title": src_title,
                    "source_url": src_url,
                })
                target_checks.append({
                    "label": lbl,
                    "kind": kind,
                    "verified": False,
                    "reason": mismatch_reason,
                })
                unverified_targets.append(lbl)
                warnings.append(mismatch_reason)
                continue

        target_checks.append({"label": lbl, "kind": kind, "verified": True, "evidence_count": len(matching_evs)})

    is_non_archive_vault_or_mail = (
        knowledge_type in {"email", "vault"}
        or is_uploaded_doc_mode
        or (
            bool(exec_tool_set & {"list_inbox_emails", "search_emails", "manage_mail_style", "search_password_vault"})
            and not bool(exec_tool_set & {"search_archive", "read_archive_document", "search_archive_tables"})
        )
    )

    # Yanıt bir alanı "yok/bulunamadı" diye kapatırken kanıt aynı alanda sayısal değer içeriyorsa
    # hedefi doğrulanmış sayma; aksi halde çelişkili çekimser iddia completed görünür.
    contradicted_claims = (
        []
        if is_non_archive_vault_or_mail
        else detect_contradicted_missing_info_claims(ans_body, evidence_entries, raw_q)
    )
    if contradicted_claims:
        warnings.extend(contradicted_claims)
        unverified_targets.append("Eksik bilgi iddiası")
        target_checks.append({
            "label": "Eksik bilgi iddiası",
            "kind": "claim_contradiction",
            "verified": False,
            "reason": contradicted_claims[0],
        })

    case_site_errs = (
        []
        if is_non_archive_vault_or_mail
        else (
            detect_case_and_person_attribution_errors(
                ans_body,
                evidence_entries,
                question=raw_q,
                prepared_context=prepared_context,
            )
            + detect_site_attribution_errors(
                ans_body,
                evidence_entries,
                question=raw_q,
                prepared_context=prepared_context,
            )
            + detect_procedural_completion_contradictions(ans_body, evidence_entries)
        )
    )
    if case_site_errs:
        for cse in case_site_errs:
            if cse not in warnings:
                warnings.append(cse)
        unverified_targets.append("Kişi/dava/şantiye aidiyeti")
        target_checks.append({
            "label": "Kişi/dava/şantiye aidiyeti",
            "kind": "attribution",
            "verified": False,
            "reason": case_site_errs[0],
        })

    all_verified = (
        not whole_abstained
        and not missing_targets
        and not unverified_targets
        and (all(tc.get("verified") for tc in target_checks) if target_checks else True)
    )
    return {
        "applicable": bool(target_specs) or whole_abstained or bool(case_site_errs),
        "all_verified": all_verified,
        "whole_abstained": whole_abstained,
        "target_checks": target_checks,
        "missing_targets": missing_targets,
        "unverified_targets": unverified_targets,
        "warnings": warnings,
        "location_mismatches": location_mismatches,
    }


_HR_IGB_QUERY_RE = re.compile(
    r"\b(?:igb|isg|isci\s+sagligi|ozluk|personel\w*|ise\s+giris|ayrilis|is\s+sozlesme\w*|"
    r"bordro\w*|puantaj\w*|kimlik\w*|tckn|ikametgah|sabika|zimmet\w*)\b",
    re.IGNORECASE,
)
_GEOTECH_QUERY_CUE_RE = re.compile(
    r"\b(?:geoteknik|sondaj\w*|zemin\s+etud\w*|zemin\s+etut\w*|veri\s+rapor\w*|"
    r"presiyometre|inklinometre|inclinometre|deplasman|egilme\s+momenti|moment|"
    r"fore\s+kazik|iksa|jet\s+grout|temel\s+etud\w*|kuyu\s+log\w*|spt|cpt|"
    r"plaxis|shear\s+force|bending\s+moment)\b",
    re.IGNORECASE,
)
_INVOICE_HAKEDIS_QUERY_RE = re.compile(
    r"\b(?:fatura\w*|hakedis\w*|mizan\w*|matrah\w*|kdv|odeme\w*|irsaliye\w*|ekstre\w*|cari)\b",
    re.IGNORECASE,
)
_HEALTH_INSURANCE_QUERY_RE = re.compile(
    r"\b(?:tss|tamamlayici\s+saglik|saglik\s+sigorta\w*|ozel\s+saglik|sigorta\s+borsam)\b",
    re.IGNORECASE,
)
_VEHICLE_TRAFFIC_NOISE_RE = re.compile(
    r"\b(?:trafik\s+sigorta\w*|kasko\w*|arac\s+sigorta\w*|zorunlu\s+mali|plaka\w*|ruhsat\w*)\b",
    re.IGNORECASE,
)
_TR_PLATE_RE = re.compile(r"\b(?:0[1-9]|[1-7]\d|8[01])\s*[A-Za-z]{1,3}\s*\d{2,4}\b")
_CONSTRUCTION_OFFER_NOISE_RE = re.compile(
    r"\b(?:fore\s+kazik|jet\s+grout|iksa|ankraj|sondaj\w*|zemin\s+etud\w*|geoteknik|sfinsaat|"
    r"ihale\s+dosya\w*|yapim\s+is\w*|insaat\s+sozlesme\w*|mali\s+sigorta\w*|mali\s+sorumluluk|all\s*risk)\b",
    re.IGNORECASE,
)
_ORG_SUFFIX_WORDS = frozenset({
    "beton", "tekstil", "insaat", "muhendislik", "yapi", "holding", "grup",
    "sigorta", "borsam", "lojistik", "nakliyat", "makine", "madencilik",
    "elektrik", "otomotiv", "ticaret", "sanayi", "enerji", "turizm",
})
_ORG_MODIFIER_SKIP = frozenset({
    "bir", "bu", "su", "o", "tum", "butun", "ilgili", "yeni", "eski", "genel",
    "ozel", "saglik", "trafik", "kasko", "zemin", "fore", "hazir", "kalin",
    "dokme", "hangi", "neler", "nedir", "ve", "ile", "veya", "icin", "olan",
    "arac", "kamyon", "otobus", "bina", "temel", "kazik", "santiye", "proje",
    "rapor", "raporu", "fatura", "faturasi", "teklif", "teklifi", "belge",
    "dosya", "kayit", "arsiv", "toplam", "bedel", "tutar",
    "gelen", "giden", "gonderilen", "iletilen", "sunulan", "alinan", "verilen",
    "yapilan", "ait", "dair", "iliskin", "onceki", "sonraki", "gecen", "guncel",
    "mevcut", "istenen", "hazirlanan", "duzenlenen", "ekli", "ekteki", "yazilan",
})
_EMAIL_FOLDER_LABEL_RE = re.compile(
    r"(?:\bklasor\s*:\s*(?:gelen\s+kutusu(?:\s*\(\s*inbox\s*\))?|gonderilen(?:\s+kutusu)?(?:\s*\(\s*sent\s*\))?)|"
    r"\bgelen\s+kutusu\s*\(\s*inbox\s*\)|"
    r"\bgonderilen(?:\s+kutusu)?\s*\(\s*sent\s*\))"
)
_STRONG_PROJECT_SITE_STOPWORDS = frozenset({
    "istanbul", "ankara", "izmir", "turkiye", "santiye", "santiyesi", "santiyesinde",
    "santiyeleri", "santiyelerdeki", "proje", "projesi", "projesinde", "projeleri",
    "projelerdeki", "motorin", "mazot", "yakit", "arac", "hakedis",
    "fatura", "faturalari", "faturasi", "faturalarini", "toplam", "toplami", "tutar", "tutari",
    "maliyet", "maliyeti", "gider", "gideri", "giderleri", "giderlerini",
    "odeme", "odemesi", "personel", "dosya", "dosyasi", "dosyalari",
    "belge", "belgesi", "belgeleri", "rapor", "raporu", "raporlari",
    "listele", "listesi", "listesini", "dokumu", "dokumunu", "bul", "getir",
    "nedir", "nelerdir", "neler", "kac", "kactir", "hangi", "nerede",
    "varsa", "yoksa", "hakkinda", "ilgili", "icin", "deki", "daki", "dekini", "dakini",
    "bilgisi", "bilgileri", "durumu", "durumunu",
    "tarih", "tarihi", "kapanis", "kapandi",
    "igb", "isg", "sgk", "tss", "sigorta", "teklif", "teklifi", "teklifleri",
    "beton", "arti", "zemin", "etut", "etud", "sondaj", "geoteknik", "kazik",
    "fore", "iksa", "ankraj", "dava", "davasi", "bilirkisi", "durusma",
    "kayit", "kaydi", "kayitlar", "kayitlari", "kayitlarini", "takip", "takibi",
    "tablo", "tablosu", "cetvel", "cetveli", "ikmal", "ikmali",
    "2020", "2021", "2022", "2023", "2024", "2025", "2026", "2027",
})


def _is_person_hr_query_text(text: str) -> bool:
    norm = _fold_tr(text or "")
    if not norm:
        return False
    return bool(_HR_IGB_QUERY_RE.search(norm)) and not bool(_GEOTECH_QUERY_CUE_RE.search(norm))


def _is_invoice_hakedis_query_text(text: str) -> bool:
    norm = _fold_tr(text or "")
    if not norm:
        return False
    return bool(_INVOICE_HAKEDIS_QUERY_RE.search(norm)) and not bool(_GEOTECH_QUERY_CUE_RE.search(norm))


def _is_insurance_health_query_text(text: str) -> bool:
    norm = _fold_tr(text or "")
    if not norm:
        return False
    return (
        bool(_HEALTH_INSURANCE_QUERY_RE.search(norm))
        and not bool(_VEHICLE_TRAFFIC_NOISE_RE.search(norm))
        and not bool(_CONSTRUCTION_OFFER_NOISE_RE.search(norm))
    )


def _has_vehicle_insurance_or_construction_noise(text: str) -> bool:
    raw = str(text or "")
    norm = _fold_tr(raw)
    if _VEHICLE_TRAFFIC_NOISE_RE.search(norm) or _TR_PLATE_RE.search(raw):
        return True
    if _CONSTRUCTION_OFFER_NOISE_RE.search(norm):
        return True
    return False


def _extract_multiword_org_phrases(question: str) -> list[tuple[str, str]]:
    """Sorgudaki bitişik firma/kurum adlarını (ör. 'artı beton', 'sigorta borsam') çıkarır."""
    norm = _fold_tr(question or "")
    if not norm:
        return []
    tokens = re.findall(r"[a-z0-9]+", norm)
    phrases: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for idx in range(len(tokens) - 1):
        w1, w2 = tokens[idx], tokens[idx + 1]
        if len(w1) < 3 or len(w2) < 3 or w1.isdigit() or w2.isdigit():
            continue
        if w2 in _ORG_SUFFIX_WORDS and w1 not in _ORG_MODIFIER_SKIP:
            pair = (w1, w2)
            if pair not in seen:
                seen.add(pair)
                phrases.append(pair)
    return phrases


def _text_matches_org_phrase(blob_fold: str, phrase: tuple[str, str]) -> bool:
    w1, w2 = phrase
    if re.search(rf"\b{re.escape(w1)}[\s\-_.]*{re.escape(w2)}\b", blob_fold):
        return True
    return False


def _is_geotech_or_indirect_report(fn_fp_f: str, txt_f: str) -> bool:
    """Belge veya parça içeriğinin jeoteknik/sondaj/deplasman/moment raporu olup olmadığını belirler."""
    fn_geotech = any(
        k in fn_fp_f
        for k in (
            "geoteknik", "sondaj", "zemin etud", "zemin etut", "veri rapor",
            "presiyometre", "inklinometre", "inclinometre", "fore kazik", "iksa", "jet grout",
        )
    )
    has_fin_or_legal_doc = any(
        k in txt_f
        for k in (
            "fatura", "ettn", "matrah", "kdv", "odenecek tutar", "mal hizmet",
            "mahkeme", "davaci", "davali", "bilirkisi", "durusma", "ise giris", "ozluk", "igb",
        )
    )
    if fn_geotech and not has_fin_or_legal_doc:
        return True
    txt_geotech = any(
        k in txt_f
        for k in (
            "deplasman", "egilme momenti", "inklinometre", "inclinometre",
            "presiyometre", "sondaj log", "zemin etudu", "zemin etutu",
            "geoteknik rapor", "tasima gucu", "yatak katsayisi", "spt darbe",
            "disp. min", "disp. max", "shear force", "bending moment", "axial force", "plaxis",
        )
    )
    if txt_geotech and not has_fin_or_legal_doc:
        return True
    return False


def _is_empty_header_or_address_chunk(text: str) -> bool:
    """Parçanın yalnızca kısa adres, ünvan veya boş tablo başlığından oluşup oluşmadığını belirler."""
    raw = str(text or "").strip()
    if not raw:
        return True
    cleaned = re.sub(r"\[(?:Bölüm|Bolum|Tablo Sütunları|Tablo Sutunlari|Sayfa|Çalışma Sayfası|Calisma Sayfasi)[^\]]*\]", " ", raw, flags=re.IGNORECASE)
    cleaned = _HQ_ADDRESS_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[|:\-–—_/]+", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) < 80 and not _extract_significant_numbers(cleaned):
        return True
    c_fold = _fold_tr(cleaned)
    if len(cleaned) < 130 and any(
        k in c_fold for k in ("mahallesi", "mah.", "sokak", "sok.", "vergi dairesi", "vkn", "tckn", "sayin")
    ) and not _extract_significant_numbers(cleaned):
        return True
    return False


def _is_citation_or_evidence_domain_mismatched(
    item: dict[str, Any],
    *,
    question: str = "",
    target_person: str = "",
    target_site_tokens: Sequence[str] = (),
    ev_text: str = "",
    is_lawsuit_q: Optional[bool] = None,
) -> bool:
    """Tek bir atıf veya kanıt kaydının sorgunun kişi/şantiye/e-posta/alan/kurum kapsamıyla çelişip çelişmediğini denetler."""
    if not isinstance(item, dict):
        return False
    stype = str(item.get("source_type") or "archive").strip().lower()
    if stype in {"web", "vault", "attached", "clock"}:
        return False

    q_norm = _normalize_for_match(question or "")
    fn_s = str(item.get("file_name") or "")
    raw_fp_s = str(item.get("file_path") or "")
    raw_fld_s = str(item.get("folder_path") or "")
    fp_s = (
        _narrow_archive_rel_path(raw_fp_s)
        if raw_fp_s
        else (_narrow_archive_rel_path(raw_fld_s, is_dir=True) if raw_fld_s else "")
    )
    body_s = str(ev_text or item.get("text") or item.get("content") or item.get("snippet") or item.get("excerpt") or "")
    fn_fp_f = _normalize_for_match(f"{fn_s} {fp_s}")
    txt_f = _normalize_for_match(body_s)
    full_f = f"{fn_fp_f} {txt_f}"

    if stype == "email":
        sec_f = _normalize_for_match(str(item.get("section_title") or ""))
        em_blob = f"{fn_fp_f} {sec_f} {txt_f}"
        # Standart klasör etiketleri ('Gelen Kutusu (inbox)' / 'Gönderilen (sent)') kurum adı eşleşmesinde yanlış pozitif budamaya yol açmamalı.
        em_org_blob = _EMAIL_FOLDER_LABEL_RE.sub(" ", em_blob)
        if _is_insurance_health_query_text(question):
            has_health_cue = any(
                k in em_blob for k in ("tss", "tamamlayici saglik", "saglik sigorta", "ozel saglik", "sigorta borsam", "sigortaborsam")
            )
            if not has_health_cue and _has_vehicle_insurance_or_construction_noise(f"{fn_s} {body_s}"):
                return True
            if not has_health_cue and "sigorta borsam" in q_norm and "borsam" not in em_blob and "tss" not in em_blob:
                return True
        org_phrases = _extract_multiword_org_phrases(question)
        for phr in org_phrases:
            if not _text_matches_org_phrase(em_org_blob, phr):
                if any(re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", em_org_blob) for tok in phr):
                    return True
        return False

    if target_person:
        dp = _extract_davalar_person_from_path(raw_fp_s or raw_fld_s)
        if dp and not _names_match_folded(target_person, dp):
            return True

    lawsuit_flag = _is_lawsuit_query_text(question or "") if is_lawsuit_q is None else bool(is_lawsuit_q)
    if lawsuit_flag:
        if any(ind in fn_fp_f for ind in _INDIRECT_NON_LAWSUIT_CUES) and not any(ind in q_norm for ind in _INDIRECT_NON_LAWSUIT_CUES):
            return True
        if _is_geotech_or_indirect_report(fn_fp_f, txt_f) and not _GEOTECH_QUERY_CUE_RE.search(q_norm):
            return True

    if _is_person_hr_query_text(question):
        if any(ind in fn_fp_f for ind in ("hakedis", "metraj", "mazot", "motorin")) and not any(ind in q_norm for ind in ("hakedis", "metraj", "mazot", "motorin")):
            return True
        if _is_geotech_or_indirect_report(fn_fp_f, txt_f):
            return True

    if _is_invoice_hakedis_query_text(question):
        if _is_geotech_or_indirect_report(fn_fp_f, txt_f):
            return True
        if (
            not any(k in q_norm for k in ("sartname", "sozlesme", "tarif", "yonetmelik"))
            and any(k in full_f for k in ("genel sartname", "teknik sartname", "yapim yontemi"))
            and not any(k in full_f for k in ("fatura", "hakedis", "ettn", "matrah", "kdv", "odenecek"))
        ):
            return True

    if _is_insurance_health_query_text(question):
        if _has_vehicle_insurance_or_construction_noise(f"{fn_s} {fp_s} {body_s}") and not any(
            k in full_f for k in ("tss", "tamamlayici saglik", "saglik sigorta", "sigorta borsam")
        ):
            return True

    org_phrases = _extract_multiword_org_phrases(question)
    for phr in org_phrases:
        if not _text_matches_org_phrase(full_f, phr):
            if any(re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", full_f) for tok in phr):
                return True
            if any(k in full_f for k in ("genel sartname", "teknik sartname", "ihale dosyasi", "yapim yontemi", "birim fiyat tarif")):
                return True

    ev_proxy = {
        "file_name": fn_s,
        "file_path": fp_s if raw_fp_s else "",
        "folder_path": "" if raw_fp_s else fp_s,
        "text": body_s,
    }
    if _is_hq_address_only_site_mismatch(ev_proxy, target_site_tokens, query_norm=q_norm):
        return True

    # Sorguda belirgin bir proje/şantiye adı (ör. 'Tersane', 'RAMS', 'Ayazağa') varsa farklı şantiye dosyalarını ele
    if not target_site_tokens and q_norm:
        proj_q_toks = [
            t for t in re.findall(r"[a-z0-9]{4,}", q_norm)
            if t not in _STRONG_PROJECT_SITE_STOPWORDS and not t.isdigit()
        ]
        # Sorgu yakıt/şantiye/dosya içerikli olup bilinen başka bir şantiye marker'ı veya proje klasörü taşıyan ama hedef belirtecini taşımayan kaydı ele
        if proj_q_toks and any(k in q_norm for k in ("mazot", "motorin", "yakit", "santiye", "igb", "personel", "hakedis")):
            other_markers_in_doc = [
                m for m in _KNOWN_OTHER_SITE_MARKERS
                if re.search(rf"(?<![a-z0-9]){re.escape(m)}(?![a-z0-9])", fn_fp_f)
            ]
            in_project_folder = any(
                re.search(rf"(?<![a-z0-9]){re.escape(seg)}(?![a-z0-9])", fn_fp_f)
                for seg in ("projeler", "guncel projeler", "santiyeler", "aapasif")
            )
            if (other_markers_in_doc and not any(m in q_norm for m in other_markers_in_doc)) or in_project_folder:
                full_tokens = set(re.findall(r"[a-z0-9]+", full_f))
                has_proj_match = any(
                    (pt in full_tokens)
                    or (len(pt) >= 5 and any(ft.startswith(pt) and len(ft) <= len(pt) + 4 for ft in full_tokens))
                    for pt in proj_q_toks
                )
                if not has_proj_match:
                    return True

    return False


def _citation_sha256_loc_key(cit: dict[str, Any]) -> tuple[Any, ...]:
    if cit.get("sheet_name") or cit.get("row_index") is not None or cit.get("cell_address"):
        return (
            "table",
            str(cit.get("sheet_name") or "").strip(),
            cit.get("row_index"),
            str(cit.get("cell_address") or "").strip(),
        )
    if cit.get("chunk_index") is not None:
        try:
            return ("chunk", int(cit["chunk_index"]))
        except (TypeError, ValueError):
            pass
    if cit.get("section_id"):
        return ("sec", str(cit["section_id"]).strip(), cit.get("page_number"))
    if cit.get("page_number") is not None:
        return ("page", cit.get("page_number"))
    if cit.get("char_start") is not None:
        return ("range", cit.get("char_start"), cit.get("char_end"))
    return ("doc",)


def deduplicate_citations_by_sha256(citations: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aynı SHA-256 ve parça/bölüm/sayfa konumuna sahip mükerrer atıfları tek kanonik atıfta birleştirir."""
    if not citations:
        return []
    deduped: list[dict[str, Any]] = []
    by_sha_loc: dict[tuple[str, tuple[Any, ...]], dict[str, Any]] = {}
    for raw in citations:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        sha_val = str(item.get("sha256") or "").strip().lower()
        if not sha_val or item.get("doc_id") is None:
            deduped.append(item)
            continue
        key = (sha_val, _citation_sha256_loc_key(item))
        canonical = by_sha_loc.get(key)
        if canonical is None:
            by_sha_loc[key] = item
            deduped.append(item)
            continue

        # Kanonik atıftaki eksik metadata alanlarını tamamla, farklı doc_id/klasör kopyalarını duplicate_locations'a ekle
        for field_name in ("snippet", "excerpt", "page_number", "section_id", "chunk_id", "sheet_name", "cell_address", "source_value"):
            if canonical.get(field_name) in (None, "") and item.get(field_name) not in (None, ""):
                canonical[field_name] = item[field_name]
        dup_did = item.get("doc_id")
        can_did = canonical.get("doc_id")
        if dup_did != can_did:
            dups = list(canonical.get("duplicate_locations") or [])
            known_dup_ids = {d.get("doc_id") for d in dups if isinstance(d, dict)}
            if dup_did not in known_dup_ids:
                fp_str = str(item.get("file_path") or "").strip()
                dups.append({
                    "doc_id": dup_did,
                    "file_name": str(item.get("file_name") or ""),
                    "file_path": fp_str,
                    "folder": _extract_folder_path(fp_str, tail_parts=4) if fp_str else "",
                })
                canonical["duplicate_locations"] = dups
    return deduped


def derive_verified_evidence_calculations(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    existing_calculations: Optional[Sequence[dict[str, Any]]] = None,
    question: str = "",
) -> list[dict[str, Any]]:
    """Yanıtta fatura/hakediş kalemlerinden türetilen kesin toplam/farkları doğrulanmış calculations kaydı olarak çıkarır."""
    if not answer or not evidence_entries:
        return []
    source_blob = "\n".join(
        f"{e.get('text') or e.get('content') or e.get('snippet') or ''}\n"
        f"| {e.get('file_name') or ''} | {e.get('source_value') or ''}"
        for e in evidence_entries
        if isinstance(e, dict)
    )
    if not source_blob.strip():
        return []
    bad_nums = unsupported_numbers(answer, source_blob, calculations=existing_calculations)
    if not bad_nums:
        return []

    def _collect_dec_map(txt: str) -> dict[Decimal, str]:
        out_m: dict[Decimal, str] = {}
        cleaned = _strip_structural_ordinals_and_dates(_strip_written_dates(txt))
        for m in _UNIT_NUMBER_RE.finditer(cleaned):
            raw_t = m.group(1)
            canon = _canonical_num(raw_t)
            if not canon:
                continue
            try:
                d_val = Decimal(canon)
            except InvalidOperation:
                continue
            full_m = m.group(0).lower()
            has_unit = any(u in full_m for u in ("tl", "try", "usd", "eur", "₺", "$", "€", "%", "kg"))
            if not has_unit and "." not in canon and (0 <= d_val <= 20 or 1800 <= d_val <= 2100):
                continue
            out_m.setdefault(d_val, raw_t)
        return out_m

    src_dec_map = _collect_dec_map(source_blob)
    if not src_dec_map:
        return []

    ans_dec_map = _collect_dec_map(answer)
    ans_grounded_ops: list[tuple[Decimal, str]] = [
        (d, raw) for d, raw in ans_dec_map.items() if d in src_dec_map and d > Decimal("0")
    ]
    # Eğer yanıt içinde yeterli sayıda işlenen yoksa fatura/hakediş kanıtlarındaki tutarlardan aday havuzu oluştur
    ev_ops: list[tuple[Decimal, str]] = list(ans_grounded_ops)
    for e in evidence_entries:
        if not isinstance(e, dict):
            continue
        e_txt = str(e.get("text") or e.get("content") or e.get("snippet") or "")
        for d, raw in _collect_dec_map(e_txt).items():
            if d > Decimal("0") and all(existing_d != d for existing_d, _ in ev_ops):
                ev_ops.append((d, raw))
                if len(ev_ops) >= 24:
                    break
        if len(ev_ops) >= 24:
            break

    derived: list[dict[str, Any]] = []
    already_results = {
        _canonical_num(str(c.get("result") or c.get("result_value") or ""))
        for c in (existing_calculations or ())
        if isinstance(c, dict) and c.get("verified", True) is not False
    }

    count_unit_re = re.compile(
        r"\b(\d+)\s*(?:kişi|kisi|sigortalı|sigortali|adet|çalışan|calisan|personel|aile|üye|uye)\b",
        re.IGNORECASE,
    )
    ans_count_vals: list[tuple[Decimal, str]] = []
    for e in evidence_entries:
        if not isinstance(e, dict):
            continue
        e_txt = str(e.get("text") or e.get("content") or e.get("snippet") or "")
        for cm in count_unit_re.finditer(e_txt):
            c_raw = cm.group(1)
            try:
                c_dec = Decimal(c_raw)
            except InvalidOperation:
                continue
            if c_dec > Decimal("0"):
                ans_count_vals.append((c_dec, c_raw))

    for bad_tok in bad_nums:
        bad_canon = _canonical_num(bad_tok)
        if not bad_canon or bad_canon in already_results:
            continue
        try:
            target_dec = Decimal(bad_canon)
        except InvalidOperation:
            continue
        has_count_unit_in_ans = bool(
            re.search(
                rf"\b{re.escape(bad_tok)}\s*(?:kişi|kisi|sigortalı|sigortali|adet|çalışan|calisan|personel|aile|üye|uye)\b",
                answer,
                re.IGNORECASE,
            )
        )
        if target_dec <= Decimal("20") and "." not in bad_canon:
            if has_count_unit_in_ans and len(ans_count_vals) >= 2:
                from itertools import combinations
                c_pool = ans_count_vals[:16]
                matched_count_ops: list[tuple[Decimal, str]] = []
                for sz in range(2, min(9, len(c_pool) + 1)):
                    for comb in combinations(c_pool, sz):
                        if sum(item[0] for item in comb) == target_dec:
                            matched_count_ops = list(comb)
                            break
                    if matched_count_ops:
                        break
                if matched_count_ops:
                    expr_c = " + ".join(raw for _, raw in matched_count_ops)
                    res_c = str(int(target_dec))
                    derived.append({
                        "operation": "SUM",
                        "expression": expr_c,
                        "result": res_c,
                        "formatted_result": res_c,
                        "unit": "kişi",
                        "verified": True,
                    })
                    already_results.add(bad_canon)
            continue

        matched_op_kind: Optional[str] = None
        matched_ops: list[tuple[Decimal, str]] = []

        # 1) Öncelik: yanıtta doğrudan anılan kaynaklı sayılar arasında 2..5 öğeli toplam veya 2 öğeli fark
        pool = ans_grounded_ops if len(ans_grounded_ops) >= 2 else ev_ops
        for raw_pool in ([ans_grounded_ops, ev_ops] if len(ans_grounded_ops) >= 2 else [ev_ops]):
            search_pool = [(d, raw) for d, raw in raw_pool if d > Decimal("0")]
            n_p = len(search_pool)
            for i in range(n_p):
                for j in range(i + 1, n_p):
                    if search_pool[i][0] + search_pool[j][0] == target_dec:
                        matched_op_kind = "SUM"
                        matched_ops = [search_pool[i], search_pool[j]]
                        break
                    if abs(search_pool[i][0] - search_pool[j][0]) == target_dec:
                        matched_op_kind = "SUBTRACT"
                        hi, lo = (search_pool[i], search_pool[j]) if search_pool[i][0] >= search_pool[j][0] else (search_pool[j], search_pool[i])
                        matched_ops = [hi, lo]
                        break
                if matched_ops:
                    break
            if not matched_ops and n_p >= 3:
                from itertools import combinations
                sub_pool = [(d, raw) for d, raw in search_pool if d < target_dec]
                if len(sub_pool) > 12 and target_dec != target_dec.to_integral_value():
                    frac_pool = [(d, raw) for d, raw in sub_pool if d != d.to_integral_value()]
                    if len(frac_pool) >= 3:
                        sub_pool = frac_pool
                if len(sub_pool) > 16:
                    sub_pool = sorted(sub_pool, key=lambda item: item[0], reverse=True)[:16]
                if 3 <= len(sub_pool) <= 16:
                    for sz in range(3, min(6, len(sub_pool) + 1)):
                        for comb in combinations(sub_pool, sz):
                            if sum(item[0] for item in comb) == target_dec:
                                matched_op_kind = "SUM"
                                matched_ops = list(comb)
                                break
                        if matched_ops:
                            break
            if matched_ops:
                break

        if matched_ops and matched_op_kind:
            sep = " - " if matched_op_kind == "SUBTRACT" else " + "
            expr = sep.join(raw for _, raw in matched_ops)
            unit_m = re.search(rf"{re.escape(bad_tok)}\s*(TL|TRY|USD|EUR|₺|\$|€)", answer, re.IGNORECASE)
            unit_str = unit_m.group(1).upper() if unit_m else ("TL" if "tl" in _fold_tr(answer) or "₺" in answer else "")
            derived.append({
                "operation": matched_op_kind,
                "expression": expr,
                "operands": [raw for _, raw in matched_ops],
                "result": bad_canon,
                "result_value": float(target_dec),
                "formatted_result": bad_tok,
                "unit": unit_str,
                "verified": True,
                "is_exact_math": True,
                "summary": f"{expr} = {bad_tok}" + (f" {unit_str}" if unit_str else ""),
            })
            already_results.add(bad_canon)

    return derived


def prune_supporting_citations(
    question: str,
    answer: str,
    citations: Sequence[dict[str, Any]],
    evidence_entries: Sequence[dict[str, Any]],
    *,
    rejected_namesakes: Sequence[str] = (),
    prepared_context: Optional[Any] = None,
) -> list[dict[str, Any]]:
    """Nihai yanıttaki iddiaları gerçekten destekleyen atıfları korur, ilgisiz/adaş gürültü atıflarını budar."""
    if not citations:
        return []

    rej_names = {_normalize_for_match(str(n)) for n in (rejected_namesakes or ()) if str(n or "").strip()}
    q_norm = _normalize_for_match(question or "")
    is_lawsuit_q = _is_lawsuit_query_text(question or "")
    q_case = _extract_case_person_and_context(question or "")
    target_person = q_case.get("person") or ""
    if not target_person and prepared_context is not None:
        _cu = getattr(prepared_context, "context_used", None) or {}
        _ss = getattr(prepared_context, "session_summary", None) or _cu.get("session_summary") or {}
        _ents = _ss.get("entities") or {}
        _rp = _cu.get("resolved_persons") or _ents.get("resolved_persons") or []
        if _rp:
            target_person = str(_rp[0])
        elif _ents.get("active_person"):
            target_person = str(_ents["active_person"])
        elif _ents.get("person_history") and is_lawsuit_q:
            target_person = str(_ents["person_history"][-1].get("value") or "")
    _, target_site_tokens = _extract_target_site_info(question or "", prepared_context=prepared_context)

    ev_by_doc: dict[int, list[dict[str, Any]]] = {}
    ev_text_by_doc: dict[int, str] = {}
    ev_text_by_doc_chunk: dict[tuple[int, int], str] = {}
    ev_text_by_doc_sec: dict[tuple[int, str], str] = {}
    ev_text_by_doc_page: dict[tuple[int, int], str] = {}
    ev_text_by_url: dict[str, str] = {}
    ev_text_by_att: dict[str, str] = {}
    ev_text_by_email: dict[int, str] = {}
    ev_text_by_vault: dict[str, str] = {}

    for ev in evidence_entries:
        if not isinstance(ev, dict):
            continue
        txt = str(ev.get("text") or ev.get("content") or ev.get("snippet") or "")
        if ev.get("doc_id") is not None:
            did = int(ev["doc_id"])
            ev_by_doc.setdefault(did, []).append(ev)
            ev_text_by_doc[did] = (ev_text_by_doc.get(did, "") + "\n" + txt).strip()
            if ev.get("chunk_index") is not None:
                try:
                    ck_key = (did, int(ev["chunk_index"]))
                    ev_text_by_doc_chunk[ck_key] = (ev_text_by_doc_chunk.get(ck_key, "") + "\n" + txt).strip()
                except (TypeError, ValueError):
                    pass
            if ev.get("section_id"):
                sc_key = (did, str(ev["section_id"]))
                ev_text_by_doc_sec[sc_key] = (ev_text_by_doc_sec.get(sc_key, "") + "\n" + txt).strip()
            if ev.get("page_number") is not None:
                try:
                    pg_key = (did, int(ev["page_number"]))
                    ev_text_by_doc_page[pg_key] = (ev_text_by_doc_page.get(pg_key, "") + "\n" + txt).strip()
                except (TypeError, ValueError):
                    pass
        if ev.get("url"):
            u = str(ev["url"])
            ev_text_by_url[u] = (ev_text_by_url.get(u, "") + "\n" + txt).strip()
        if ev.get("attachment_id"):
            aid = str(ev["attachment_id"])
            ev_text_by_att[aid] = (ev_text_by_att.get(aid, "") + "\n" + txt).strip()
        if ev.get("email_message_id") is not None:
            eid = int(ev["email_message_id"])
            ev_text_by_email[eid] = (ev_text_by_email.get(eid, "") + "\n" + txt).strip()
        if ev.get("vault_entry_id"):
            vid = str(ev["vault_entry_id"])
            ev_text_by_vault[vid] = (ev_text_by_vault.get(vid, "") + "\n" + txt).strip()

    def _resolve_citation_chunk_text(c: dict[str, Any]) -> str:
        did_raw = c.get("doc_id")
        if did_raw is not None:
            try:
                did = int(did_raw)
            except (TypeError, ValueError):
                did = None
            if did is not None:
                if c.get("chunk_index") is not None:
                    try:
                        ck_txt = ev_text_by_doc_chunk.get((did, int(c["chunk_index"])))
                        if ck_txt:
                            return ck_txt
                    except (TypeError, ValueError):
                        pass
                if c.get("section_id"):
                    sc_txt = ev_text_by_doc_sec.get((did, str(c["section_id"])))
                    if sc_txt:
                        return sc_txt
                if c.get("page_number") is not None:
                    try:
                        pg_txt = ev_text_by_doc_page.get((did, int(c["page_number"])))
                        if pg_txt:
                            return pg_txt
                    except (TypeError, ValueError):
                        pass
                inline_snip = str(c.get("snippet") or c.get("excerpt") or "").strip()
                if inline_snip:
                    return inline_snip
                if did in ev_text_by_doc:
                    return ev_text_by_doc[did]
        u = str(c.get("url") or "")
        if u and u in ev_text_by_url:
            return ev_text_by_url[u]
        aid = str(c.get("attachment_id") or "")
        if aid and aid in ev_text_by_att:
            return ev_text_by_att[aid]
        if c.get("email_message_id") is not None:
            try:
                eid = int(c["email_message_id"])
                if eid in ev_text_by_email:
                    return ev_text_by_email[eid]
            except (TypeError, ValueError):
                pass
        vid = str(c.get("vault_entry_id") or "")
        if vid and vid in ev_text_by_vault:
            return ev_text_by_vault[vid]
        return str(c.get("snippet") or c.get("excerpt") or c.get("section_title") or c.get("file_name") or "")

    active_att_ids: set[str] = set()
    if prepared_context is not None:
        for att_item in getattr(prepared_context, "_current_attachments", None) or ():
            if isinstance(att_item, dict):
                aid_val = str(att_item.get("attachment_id") or att_item.get("id") or "").strip()
                if aid_val:
                    active_att_ids.add(aid_val)
        wb_st_ctx = getattr(prepared_context, "_workbook_state", None)
        if isinstance(wb_st_ctx, dict):
            act_wb = wb_st_ctx.get("active_attachment")
            if isinstance(act_wb, dict):
                aid_val = str(act_wb.get("attachment_id") or act_wb.get("id") or "").strip()
                if aid_val:
                    active_att_ids.add(aid_val)
        word_st_ctx = getattr(prepared_context, "_word_state", None)
        if isinstance(word_st_ctx, dict) and word_st_ctx.get("active_id"):
            active_att_ids.add(str(word_st_ctx["active_id"]).strip())
        _cu_ctx = getattr(prepared_context, "context_used", None) or {}
        for tid in _cu_ctx.get("target_attachment_ids") or ():
            if str(tid or "").strip():
                active_att_ids.add(str(tid).strip())
        if not _cu_ctx.get("topic_shifted"):
            for s_att in getattr(prepared_context, "session_attachments", None) or ():
                if isinstance(s_att, dict):
                    aid_val = str(s_att.get("attachment_id") or s_att.get("id") or "").strip()
                    if aid_val:
                        active_att_ids.add(aid_val)

    def _is_active_attached(c: dict[str, Any]) -> bool:
        if c.get("source_type") != "attached":
            return False
        aid = str(c.get("attachment_id") or c.get("id") or "").strip()
        if not active_att_ids:
            return True
        return (aid in active_att_ids) if aid else True

    def _is_mismatched_citation(c: dict[str, Any]) -> bool:
        fn_s = str(c.get("file_name") or "")
        if _normalize_for_match(fn_s) in rej_names:
            return True
        if c.get("source_type") in {"web", "vault", "attached"}:
            return False
        doc_evs = ev_by_doc.get(int(c["doc_id"]), []) if c.get("doc_id") is not None else []
        c_copy = dict(c)
        if not c_copy.get("file_path") and doc_evs:
            c_copy["file_path"] = str(doc_evs[0].get("file_path") or doc_evs[0].get("folder_path") or "")
        chunk_txt = _resolve_citation_chunk_text(c_copy)
        return _is_citation_or_evidence_domain_mismatched(
            c_copy,
            question=question,
            target_person=target_person,
            target_site_tokens=target_site_tokens,
            ev_text=chunk_txt,
            is_lawsuit_q=is_lawsuit_q,
        )

    base_cits = [c for c in citations if isinstance(c, dict) and not _is_mismatched_citation(c)]
    if not base_cits:
        return []

    is_bulk_list_query = bool(
        any(k in q_norm for k in ("tum ", "butun ", "listele", "dokumanlari bul", "belgelerini bul", "belgeleri bul"))
        and len(base_cits) >= 3
    )

    ans_clean = _strip_markdown_sources_footer(answer or "")
    ans_norm = _normalize_for_match(ans_clean)
    whole_abstained = answer_indicates_missing_info(ans_clean)

    # Yanıt tamamen "bulunamadı/bilinmiyor" ise ilgisiz web veya reddedilen kaynakları at
    if whole_abstained:
        kept_abs: list[dict[str, Any]] = []
        ans_sents_abs = [s.strip() for s in re.split(r"(?<=[.!?\n])\s+|\n+", ans_clean) if s.strip()]
        for c in base_cits:
            if _is_active_attached(c):
                kept_abs.append(c)
                continue
            fn_norm = _normalize_for_match(str(c.get("file_name") or ""))
            url_low = str(c.get("url") or "").lower()
            if c.get("source_type") == "web":
                if (fn_norm and len(fn_norm) >= 6 and fn_norm in ans_norm) or (url_low and url_low in ans_clean.lower()):
                    kept_abs.append(c)
                continue
            if fn_norm and fn_norm in ans_norm:
                mentioned_only_in_disclaimer = all(
                    _is_sentence_disclaiming_attribution(_normalize_for_match(s))
                    for s in ans_sents_abs
                    if fn_norm in _normalize_for_match(s)
                )
                if not mentioned_only_in_disclaimer:
                    kept_abs.append(c)
        return deduplicate_citations_by_sha256(kept_abs)

    # Cevaptaki anlamlı içerik tokenlarını ve sayısal değerleri çıkar
    ans_words = {
        t for t in re.findall(r"[a-z0-9]{4,}", ans_norm)
        if t not in _POLARITY_STOPWORDS and t not in _GENERIC_ENTITY_SKIP
    }
    q_words = _content_tokens(question or "")
    ans_nums = set(re.findall(r"\b\d+(?:[.,]\d+)?\b", ans_norm))
    ans_canon_nums = {
        cn for cn in (_canonical_num(n) for n in ans_nums)
        if cn is not None and not (cn.isdigit() and 0 <= int(cn) <= 20)
    }
    is_amount_query = bool(_is_invoice_hakedis_query_text(question or "") or any("." in cn or len(cn) >= 4 for cn in ans_canon_nums))

    scored_entries: list[tuple[int, int, bool, dict[str, Any]]] = []
    doc_best_content: dict[int, int] = {}
    doc_cit_count: dict[int, int] = {}
    for c in base_cits:
        fn = str(c.get("file_name") or "")
        fn_norm = _normalize_for_match(fn)
        u = str(c.get("url") or "")
        ev_blob = _resolve_citation_chunk_text(c)
        is_empty_frag = _is_empty_header_or_address_chunk(ev_blob)

        chunk_norm = _normalize_for_match(ev_blob)
        chunk_words = {t for t in re.findall(r"[a-z0-9]{4,}", chunk_norm) if t not in _POLARITY_STOPWORDS}
        chunk_nums = set(re.findall(r"\b\d+(?:[.,]\d+)?\b", chunk_norm))
        chunk_canon_nums = {cn for cn in (_canonical_num(n) for n in chunk_nums) if cn is not None}

        content_score = len(ans_words & chunk_words) + 4 * len(ans_canon_nums & chunk_canon_nums)
        if is_bulk_list_query:
            content_score += 2 * len(q_words & chunk_words)

        score = content_score
        if not is_empty_frag and fn_norm and len(fn_norm) >= 5 and fn_norm in ans_norm:
            score += 10
        if u and u.lower() in ans_clean.lower():
            score += 10
        if any(cm in chunk_norm for cm in _COMMERCE_NOISE_CUES) and not any(cm in ans_norm for cm in _COMMERCE_NOISE_CUES):
            score = min(score, 0)
            content_score = min(content_score, 0)

        did_val = int(c["doc_id"]) if c.get("doc_id") is not None else None
        if did_val is not None:
            doc_cit_count[did_val] = doc_cit_count.get(did_val, 0) + 1
            if content_score > doc_best_content.get(did_val, 0):
                doc_best_content[did_val] = content_score

        scored_entries.append((score, content_score, is_empty_frag, c))

    # Aynı belgenin tutar/içerik taşıyan parçası varken yalnızca adres/başlık parçalarını ele
    refined_entries: list[tuple[int, int, bool, dict[str, Any]]] = []
    for score, content_score, is_empty_frag, c in scored_entries:
        did_val = int(c["doc_id"]) if c.get("doc_id") is not None else None
        if did_val is not None and doc_cit_count.get(did_val, 0) >= 2:
            if is_empty_frag and doc_best_content.get(did_val, 0) > 0:
                continue
            if is_amount_query and content_score == 0 and doc_best_content.get(did_val, 0) >= 4:
                continue
        if (
            not _is_active_attached(c)
            and is_amount_query
            and is_empty_frag
            and len(scored_entries) > 1
            and any(not ef for _, _, ef, _ in scored_entries)
        ):
            continue
        refined_entries.append((score, content_score, is_empty_frag, c))

    if not refined_entries:
        refined_entries = scored_entries

    if is_bulk_list_query:
        return deduplicate_citations_by_sha256([c for _, _, _, c in refined_entries])

    non_att_max = max((sc for sc, _, _, c in refined_entries if not _is_active_attached(c)), default=0)
    has_non_att = any(not _is_active_attached(c) for _, _, _, c in refined_entries)
    ref_max = non_att_max if has_non_att else max((sc for sc, _, _, _ in refined_entries), default=0)
    max_score = max((sc for sc, _, _, _ in refined_entries), default=0)
    if max_score >= 2:
        # En az 2 ortak içerik tokeni (veya açık dosya/URL/sayı eşleşmesi) olanları koru; aktif ekli kaynakları silme
        # ve aktif ekli kaynağın dosya adı (+10) puanı yüzünden gerçek arşiv/diğer kanıtları eşik altında bırakma
        threshold = 2 if ref_max < 6 else max(2, ref_max // 3)
        filtered = [c for sc, _, _, c in refined_entries if sc >= threshold or _is_active_attached(c)]
        if filtered:
            return deduplicate_citations_by_sha256(filtered)

    return deduplicate_citations_by_sha256([c for _, _, _, c in refined_entries])


