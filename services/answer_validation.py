"""Doğrulama katmanı: sayısal dayanak, varlık-tutar eşleşmesi ve koşul/kutupluluk kontrolü."""

from __future__ import annotations

import re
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
    # Ignore numbered list labels, markdown heading ordinals (e.g. "### 2. ..."), and bare numeric citation markers.
    answer = re.sub(r"^\s*(?:[-*•]\s+)?(?:#{1,6}\s+)?(?:\*{1,2})?\d+[.)]\s+", "", answer, flags=re.MULTILINE)
    answer = re.sub(r"\[\d+\]", "", answer)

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
}

_PROPER_PHRASE_RE = re.compile(
    r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ0-9_-]{1,}(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ0-9_-]{1,}){1,2})\b"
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
    found: list[tuple[str, str]] = []
    seen_keys: set[str] = set()
    for m in _PROPER_PHRASE_RE.finditer(seg):
        raw = m.group(1).strip()
        key = _norm_entity_key(raw)
        if key and len(key) >= 4 and key not in seen_keys:
            seen_keys.add(key)
            found.append((key, raw))
    lbl_m = _LABEL_PREFIX_RE.match(seg)
    if lbl_m:
        raw_lbl = lbl_m.group(1).strip()
        key = _norm_entity_key(raw_lbl)
        if key and len(key) >= 3 and key not in seen_keys and not re.fullmatch(r"\d+", key):
            seen_keys.add(key)
            found.append((key, raw_lbl))
    return found


def _extract_significant_numbers(seg: str) -> list[str]:
    # Strip dates like 01.09.2004 or 2024-01-01, citation markers [1], and alphanumeric project/document codes (e.g. IZ-2025-S01)
    cleaned = re.sub(r"\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b", " ", seg)
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", cleaned)
    cleaned = re.sub(r"\b[A-Za-zÇĞİÖŞÜçğıöşü0-9]*[A-Za-zÇĞİÖŞÜçğıöşü][A-Za-zÇĞİÖŞÜçğıöşü0-9]*(?:[-_][A-Za-zÇĞİÖŞÜçğıöşü0-9]+)+\b", " ", cleaned)
    cleaned = re.sub(r"\[\d+\]", " ", cleaned)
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

    for entry in evidence_entries:
        text = str(entry.get("text") or entry.get("content") or entry.get("snippet") or "")
        explicit_entity = str(entry.get("entity") or "").strip()
        file_name = str(entry.get("file_name") or "").strip()

        doc_entity_key = ""
        doc_entity_label = ""
        if explicit_entity:
            doc_entity_key = _norm_entity_key(explicit_entity)
            doc_entity_label = explicit_entity
        elif file_name:
            stem = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", file_name)
            stem_clean = re.sub(r"[_\-]+", " ", stem)
            cand_key = _norm_entity_key(stem_clean)
            if cand_key and len(cand_key) >= 4:
                doc_entity_key = cand_key
                doc_entity_label = stem_clean.strip()

        segments = re.split(r"[\n\r;]+", text)
        seg_entities_all: list[tuple[str, str]] = []
        for seg in segments:
            s_clean = seg.strip()
            if not s_clean:
                continue
            ents = _extract_entities_from_segment(s_clean)
            nums = _extract_significant_numbers(s_clean)
            if ents:
                seg_entities_all.extend(ents)
            if ents and nums:
                # If a single segment/row mentions multiple entities, pair each number with closest preceding entity
                if len(ents) == 1:
                    ek, el = ents[0]
                    entity_labels.setdefault(ek, el)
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
                            if ep <= pos or chosen is None:
                                chosen = (ek, el)
                        if chosen:
                            ek, el = chosen
                            entity_labels.setdefault(ek, el)
                            entity_numbers.setdefault(ek, set()).add(n)
                            number_owners.setdefault(n, set()).add(ek)
            elif doc_entity_key and nums:
                entity_labels.setdefault(doc_entity_key, doc_entity_label)
                for n in nums:
                    entity_numbers.setdefault(doc_entity_key, set()).add(n)
                    number_owners.setdefault(n, set()).add(doc_entity_key)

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
            unit_for_nums = re.sub(r"\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b", lambda m: " " * len(m.group(0)), unit)
            unit_for_nums = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", lambda m: " " * len(m.group(0)), unit_for_nums)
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
                # Could another entity appear closer in a comma clause before or right after?
                # (Already handled by taking closest preceding entity; if `paired_ek` is NOT in `owners`, mismatch!)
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
)

_POLARITY_STOPWORDS = {
    "ve", "veya", "ile", "icin", "olan", "bir", "bu", "su", "o", "da", "de",
    "izin", "uygun", "uygundur", "degil", "degildir", "verilmemistir", "verilmistir",
    "verilir", "verilmez", "yasak", "yasaktir", "serbesttir", "gecerli", "gecerlidir",
    "gecersizdir", "sorumlu", "sorumludur", "yukumlu", "yukumludur", "odenir", "odenmez",
    "odeme", "yapilir", "yapilmaz", "kesinlikle", "hukum", "madde", "son", "belge", "gore",
    "not", "aciklama", "bilgi", "kural", "sozlesme",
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
        f"| {e.get('file_name') or ''} | {e.get('doc_id') or ''} | {e.get('section_id') or ''} | {e.get('page_number') or ''}"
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
