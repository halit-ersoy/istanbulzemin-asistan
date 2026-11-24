"""Doğrulama katmanı: sayısal dayanak, varlık-tutar eşleşmesi ve koşul/kutupluluk kontrolü."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Optional, Sequence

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
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", token):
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
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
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
    out = re.sub(r"\[\s*\d+(?:\s*[-,–]\s*\d+)*\s*\]", "", text or "")
    # Satır veya tablo hücresi başındaki liste / başlık / bölüm numaraları (ör. "5.5. Bentonit", "### 2. Başlık", "1.2.3)")
    out = re.sub(
        r"(?:(?<=^)|(?<=[\n|]))\s*(?:[-*•]\s+)?(?:#{1,6}\s+)?(?:\*{1,2})?\d+(?:\.\d+)*[.)]\s+",
        " ",
        out,
    )
    # Üç veya daha fazla parçalı bölüm numaraları (ör. 4.2.1, 5.5.2.1)
    out = re.sub(r"(?<![\w.,/-])\d+(?:\.\d+){2,}\.?(?![\w.,/-])", " ", out)
    # Metin içi nokta bitişli bölüm numarası (ör. "... altında 5.5. Bentonit Çamuru ...")
    out = re.sub(r"(?<![\w.,/-])\d{1,2}\.\d{1,2}\.(?=\s+[A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ]+)", " ", out)
    if include_section_keywords:
        out = re.sub(
            r"\b(?:Madde|Bölüm|Bolum|Fıkra|Fikra|Bent|Kısım|Kisim|Ek|Tablo|Şekil|Sekil|Sayfa|S\.)\s*\d+(?:[./-]\d+)*\.?\b",
            " ",
            out,
            flags=re.IGNORECASE,
        )
    return out


def _calculation_allowed_tokens(calculations: Optional[Sequence[dict[str, Any]]]) -> set[str]:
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
    for d, m, y in re.findall(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", source):
        allowed.update({
            f"{int(d):02d}.{int(m):02d}.{y}", f"{int(d)}.{int(m)}.{y}",
            f"{int(d):02d}/{int(m):02d}/{y}", f"{y}-{int(m):02d}-{int(d):02d}",
            y, m, str(int(m)), d, str(int(d)),
        })
    return sorted({n for n in _NUMBER.findall(answer) if not _num_variants(n) & allowed})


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
    "tevkifat",
}

_PROPER_PHRASE_RE = re.compile(
    r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ0-9_-]{1,}(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ0-9_-]{1,}){1,4})\b"
)
_LABEL_PREFIX_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?([A-Za-zçğıöşüÇĞİÖŞÜ][A-Za-zçğıöşüÇĞİÖŞÜ0-9 _.-]{1,40}?)\s*(?::|\|)\s*(.+)$"
)
_UNIT_NUMBER_RE = re.compile(
    r"(?<!\w)(\d+(?:[.,]\d+)*)\s*(?:tl|try|usd|eur|₺|\$|€|%|kg|gr|g|m|cm|mm|gun|gün|ay|yil|yıl|adet|porsiyon|saat)?(?!\w)",
    re.IGNORECASE,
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


def _strip_structural_ordinals_and_dates(seg: str) -> str:
    cleaned = _strip_citation_and_section_ordinals(seg, include_section_keywords=True)
    # Breadcrumb / citation / heading sonrası madde veya standart numaraları (ör. "> 706. EN 12620", "Sayfa 3 · 706. EN")
    cleaned = re.sub(r"(?<=[>·:])\s*\d+(?:\.\d+)*\.(?=\s+[A-ZÇĞİÖŞÜa-zçğıöşü])", " ", cleaned)
    cleaned = re.sub(r"(?<![\w.,/-])\d{1,4}\.(?=\s+[A-ZÇĞİÖŞÜ]{2,})", " ", cleaned)
    # Standart ve telefon/faks numaraları (ör. "EN 12620", "TS 500", "212 285 39 89")
    cleaned = re.sub(r"\b(?:EN|TS|TSE|ISO|DIN|ASTM|IEC|API)\s+\d+(?:[-/]\d+)*\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?<!\w)(?:\+?\d{1,3}[\s-]+)?(?:\(?0?\d{3}\)?[\s.-]+)\d{3}[\s.-]+\d{2}[\s.-]+\d{2}(?!\w)", " ", cleaned)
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
        # Ignore small bare ordinals/counts (1..20) unless paired with a unit/currency or decimals
        if not has_unit and "." not in canon and 0 <= num_val <= 20:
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

    for entry_idx, entry in enumerate(evidence_entries):
        text = str(entry.get("text") or entry.get("content") or entry.get("snippet") or "")
        explicit_entity = str(entry.get("entity") or "").strip()
        file_name = str(entry.get("file_name") or "").strip()
        doc_scope_id = str(entry.get("doc_id") or file_name or f"__entry_{entry_idx}")

        doc_entity_key = ""
        doc_entity_label = ""
        if explicit_entity:
            doc_entity_key = _norm_entity_key(explicit_entity)
            doc_entity_label = explicit_entity
        elif file_name:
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
            nums = _extract_significant_numbers(s_clean)
            for ek, el in ents:
                content_entity_keys.add(ek)
                entity_labels.setdefault(ek, el)
                entity_docs.setdefault(ek, set()).add(doc_scope_id)

            if doc_entity_key and nums:
                entity_labels.setdefault(doc_entity_key, doc_entity_label)
                for n in nums:
                    entity_numbers.setdefault(doc_entity_key, set()).add(n)
                    number_owners.setdefault(n, set()).add(doc_entity_key)

            if ents and nums:
                # If a single segment/row mentions multiple entities, pair each number with closest preceding entity
                if len(ents) == 1:
                    ek, el = ents[0]
                    for n in nums:
                        entity_numbers.setdefault(ek, set()).add(n)
                        number_owners.setdefault(n, set()).add(ek)
                else:
                    folded_seg = _fold_tr(s_clean)
                    ent_positions: list[tuple[int, str, str]] = []
                    for ek, el in ents:
                        idx = folded_seg.find(ek)
                        if idx != -1:
                            ent_positions.append((idx, ek, el))
                    ent_positions.sort()
                    for n in nums:
                        pos = folded_seg.find(n)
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
    clean_answer = re.sub(r"\[\d+\]", "", answer)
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
        raw_units = [stripped] if stripped.startswith("|") else [u.strip() for u in re.split(r"(?<=[.!?])\s+|;", stripped) if u.strip()]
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
            is_aggregate_clause = any(w in folded_unit for w in ("toplam", "fark", "ikisinin", "birlikte", "genel toplam"))

            # Locate all known entity occurrences in this unit
            ent_spans: list[tuple[int, str]] = []
            for ek in active_entities:
                # Match whole tokens of the entity key in folded_unit
                pat = r"\b" + r"\s+".join(re.escape(part) for part in ek.split()) + r"(?:['’]?[a-z]+)?\b"
                for m in re.finditer(pat, folded_unit):
                    ent_spans.append((m.start(), ek))
            if not ent_spans:
                continue
            ent_spans.sort(key=lambda x: x[0])

            # Locate all significant numbers in this unit with positions
            unit_for_nums = _strip_structural_ordinals_and_dates(unit)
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

                owners = number_owners.get(canon_n, set())
                if not owners:
                    continue

                n_pos = nm.start()
                # Check if multiple entities appear before this number in an aggregate sentence
                preceding = [ek for pos, ek in ent_spans if pos <= n_pos]
                if is_aggregate_clause and len(set(preceding)) >= 2:
                    continue

                if preceding:
                    paired_ek = preceding[-1]
                else:
                    paired_ek = ent_spans[0][1]

                if canon_n in active_entities[paired_ek]:
                    continue
                if paired_ek in owners:
                    continue
                # Aynı belgedeki düzyazı satırı yalnızca üst belge adına yazılmışsa (rakip başka bir içerik varlığına değil) alt başlıkla çelişki sayılmaz
                owner_docs = set().union(*(entity_docs.get(o, set()) for o in owners))
                if (
                    paired_ek in content_entity_keys
                    and paired_ek not in doc_level_keys
                    and not (owners & content_entity_keys)
                    and (entity_docs.get(paired_ek, set()) & owner_docs)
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
        re.compile(r"\bizin(?:i|ler(?:i)?)?\s+verilme\w*\b|\bizni\s+yoktur\b|\bizinli\s+degil\w*\b"),
        re.compile(r"\bizin(?:i|ler(?:i)?)?\s+veril(?:ir|mektedir|mistir|di)\b|\bizinlidir\b"),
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
        re.compile(r"\bfeshedilemez\b|\bfesh(?:i)?\s+edilemez\b|\biptal\s+edilemez\b"),
        re.compile(r"\bfeshedilebilir\b|\bfesh(?:i)?\s+edilebilir\b|\biptal\s+edilebilir\b"),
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


def verify_answer_claims(
    answer: str,
    evidence_entries: Sequence[dict[str, Any]],
    calculations: Optional[Sequence[dict[str, Any]]] = None,
    knowledge_type: str = "archive",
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
        f"| {e.get('file_name') or ''} | {e.get('doc_id') or ''} | {e.get('section_id') or ''} "
        f"| {e.get('section_title') or ''} | {e.get('page_number') or ''} "
        f"| {e.get('sheet_name') or ''} | {e.get('cell_address') or ''} | {e.get('source_value') or ''}"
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
    attr_errs = detect_entity_amount_mismatches(answer, evidence_entries, calculations=calculations)
    pol_errs = detect_polarity_inversions(answer, source_blob)

    warnings: list[str] = []
    if bad_nums:
        warnings.append(f"Kaynakta veya doğrulanmış hesaplamalarda bulunmayan sayısal değerler tespit edildi: {', '.join(bad_nums)}.")
    warnings.extend(attr_errs)
    warnings.extend(pol_errs)

    num_ok = not bad_nums
    sem_ok = (not attr_errs) and (not pol_errs)
    return ValidationReport(
        verified=num_ok and sem_ok,
        numeric_verified=num_ok,
        semantic_verified=sem_ok,
        unsupported_numbers=bad_nums,
        attribution_errors=attr_errs,
        polarity_errors=pol_errs,
        warnings=warnings,
    )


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
                ORDER BY sheet_name ASC, row_index ASC, col_index ASC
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
            ORDER BY chunk_index ASC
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
            ORDER BY chunk_index ASC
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
                    "SELECT text FROM chunks WHERE doc_id = ? AND version_id = ? AND section_id = ? ORDER BY chunk_index ASC",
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
    active_ver = catalog.get_active_document_version(p_doc_id) if (catalog is not None and p_doc_id) else None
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
            if row:
                if int(row["doc_id"]) != p_doc_id:
                    reasons.append(f"Kaynak kaydı ({tbl}#{sid}) farklı bir belgeye (doc_id={row['doc_id']} != {p_doc_id}) işaret ediyor.")
                    resolved_from_source_id = -1
                elif row["version_id"] is not None:
                    resolved_from_source_id = int(row["version_id"])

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

