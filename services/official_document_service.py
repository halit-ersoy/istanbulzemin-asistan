"""İstanbulzemin Asistan — Resmî Belge Üretim, Doğrulama ve Etkileşimli Soru Kartı Servisi.

Görevler:
1. Asistan kimliğini ("İstanbulzemin Asistanıyım") belgeyi düzenleyen kurumdan ayırmak.
2. Resmî yazışma alanlarını (düzenleyen firma, görevlendirilen kişi, görev, proje/şantiye,
   belge tarihi, göreve başlama tarihi, imza yetkilisi, isteğe bağlı T.C. kimlik no) yapısal
   biçimde çıkarmak ve her alanın kaynağını (user / org_profile / archive / user_provided /
   user_skipped / blank) izlenebilir kılmak.
3. Eksik veya çakışmalı bilgileri arşivden doğrulamak; adaş (aynı adlı iki kişi) veya çoklu
   firma belirsizliğini görünür kılmak, tahmin yürütmemek.
4. T.C. kimlik numarasını yalnızca istendiğinde veya kurum şablonu gerektirdiğinde işlemek,
   11 haneli doğrulama algoritmasıyla denetlemek, sohbet geçmişi/günlüklerde asla açık basmamak.
5. Tarihi tek noktada çözmek (tarih verilmediyse ...../...../<yıl>, "bugünün tarihini yaz"
   denirse GG/AA/YYYY, açık tarih verilmişse o tarih; göreve başlama tarihi ayrı tutulur).
6. Etkileşimli soru kartlarıyla eksik bilgileri toplayıp sayfa yenilemesine dayanıklı ve
   çift tıklamaya karşı idempotent biçimde PDF'yi otomatik tamamlamak.
"""

from __future__ import annotations

import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from models.catalog_model import CatalogModel, normalize_turkish
from services.pdf_export_service import (
    PdfExportService,
    derive_clean_pdf_title,
    detect_pdf_layout_preferences,
    resolve_pdf_document_date,
    sanitize_and_validate_date_value,
)
from services.response_contract import enrich_citations, finalize_contract_fields

logger = logging.getLogger(__name__)

ASSISTANT_IDENTITY_ANSWER = (
    "İstanbulzemin Asistanıyım. Kurum arşivinizdeki belgeleri araştırmanıza, "
    "verileri analiz etmenize ve resmî belge taslakları hazırlamanıza yardımcı olurum."
)

_FORBIDDEN_ISSUING_NAMES = (
    "istanbulzemin asistan",
    "istanbulzemin asistani",
    "istanbulzemin ai",
    "istanbulzemin yapay zeka",
)

_IDENTITY_QUESTION_PATTERNS = (
    re.compile(r"^\s*(?:merhaba\s*,?\s*|selam\s*,?\s*)?sen\s+kimsin\s*[?!.]*\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:merhaba\s*,?\s*|selam\s*,?\s*)?kimsin(?:\s+sen)?\s*[?!.]*\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:merhaba\s*,?\s*|selam\s*,?\s*)?(?:kendini\s+tanit|kendini\s+tanitir\s+misin)\s*[?!.]*\s*$", re.IGNORECASE),
    re.compile(r"^\s*(?:merhaba\s*,?\s*|selam\s*,?\s*)?(?:adin\s+ne|adiniz\s+ne|ismin\s+ne|hangi\s+asistansin|ne\s+asistanisin)\s*[?!.]*\s*$", re.IGNORECASE),
    re.compile(r"^\s*who\s+are\s+you\s*[?!.]*\s*$", re.IGNORECASE),
)

_MONTHS_TR = (
    "ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran|temmuz|ağustos|agustos|"
    "eylül|eylul|ekim|kasım|kasim|aralık|aralik"
)

_DATE_NUMERIC_RE = r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b|\b\d{4}-\d{2}-\d{2}\b"
_DATE_TEXT_RE = rf"\b\d{{1,2}}\s+(?:{_MONTHS_TR})\s+\d{{4}}\b"
_ANY_DATE_RE = rf"(?:{_DATE_NUMERIC_RE}|{_DATE_TEXT_RE})"

_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:A\.?\s*Ş\.?|A\.?\s*S\.?|LTD\.?\s*ŞTİ\.?|LTD\.?\s*STI\.?|LİMİTED\s+ŞİRKETİ|LIMITED\s+SIRKETI|"
    r"ANONİM\s+ŞİRKETİ|ANONIM\s+SIRKETI|SAN\.?\s*(?:VE\s*)?TİC\.?|SAN\.?\s*(?:VE\s*)?TIC\.?)\b",
    flags=re.IGNORECASE,
)

_APPOINTMENT_LETTER_MARKERS = (
    "atama yazisi",
    "gorevlendirme yazisi",
    "atama taslagi",
    "gorevlendirme taslagi",
)

_PERSONNEL_RECORD_MARKERS = (
    "sgk",
    "bordro",
    "personel",
    "ozluk",
    "kimlik",
    "ise giris",
    "sicil",
    "kadro",
    "ekip",
    "calisan",
    "sozlesme",
    "igb",
    "iab",
)

_COMMON_ROLES = (
    ("santiye sefi", "şantiye şefi"),
    ("proje muduru", "proje müdürü"),
    ("saha muhendisi", "saha mühendisi"),
    ("is guvenligi uzmani", "iş güvenliği uzmanı"),
    ("teknik ofis muhendisi", "teknik ofis mühendisi"),
    ("geoteknik muhendisi", "geoteknik mühendisi"),
    ("harita muhendisi", "harita mühendisi"),
    ("insaat muhendisi", "inşaat mühendisi"),
    ("makine muhendisi", "makine mühendisi"),
    ("elektrik muhendisi", "elektrik mühendisi"),
    ("kalite kontrol muhendisi", "kalite kontrol mühendisi"),
    ("santiye sorumlusu", "şantiye sorumlusu"),
    ("proje koordinatoru", "proje koordinatörü"),
    ("proje sorumlusu", "proje sorumlusu"),
)

_TR_UPPER_MAP = str.maketrans({"i": "İ", "ı": "I", "ğ": "Ğ", "ü": "Ü", "ş": "Ş", "ö": "Ö", "ç": "Ç"})
_TR_LOWER_MAP = str.maketrans({"İ": "i", "I": "ı", "Ğ": "ğ", "Ü": "ü", "Ş": "ş", "Ö": "ö", "Ç": "ç"})


def tr_upper(text: str) -> str:
    return (text or "").translate(_TR_UPPER_MAP).upper()


def tr_lower(text: str) -> str:
    return (text or "").translate(_TR_LOWER_MAP).lower()


def tr_title_word(word: str) -> str:
    if not word:
        return ""
    if len(word) >= 2 and word.isupper() and any(ch.isalpha() for ch in word):
        return word
    first = word[0].translate(_TR_UPPER_MAP).upper()
    rest = word[1:].translate(_TR_LOWER_MAP).lower()
    return first + rest


def tr_title_phrase(text: str) -> str:
    tokens = (text or "").split()
    out: list[str] = []
    for tok in tokens:
        low = tr_lower(tok)
        if low in {"ve", "ile", "için", "icin", "de", "da"} and out:
            out.append(low)
        else:
            out.append(tr_title_word(tok))
    return " ".join(out)


def is_assistant_identity_question(question: str) -> bool:
    """Kullanıcı doğrudan asistanın kimliğini soruyorsa True döner."""
    norm = normalize_turkish((question or "").strip().lower())
    if not norm or len(norm) > 80:
        return False
    return any(p.match(norm) for p in _IDENTITY_QUESTION_PATTERNS)


def is_forbidden_issuing_company(name: str) -> bool:
    """Asistan ürün adının işveren/düzenleyen kurum olarak kullanılmasını engeller."""
    norm = normalize_turkish((name or "").strip().lower())
    if not norm:
        return False
    return any(norm == bad or bad in norm for bad in _FORBIDDEN_ISSUING_NAMES)


def validate_tc_kimlik_no(raw_value: str) -> tuple[bool, str, str]:
    """T.C. kimlik numarasını 11 haneli resmi algoritma ile doğrular."""
    cleaned = re.sub(r"[\s\-._]+", "", str(raw_value or "").strip())
    if not cleaned:
        return False, "", "T.C. kimlik numarası boş bırakılamaz. 11 haneli numara girin veya 'PDF'de boş bırak' seçeneğini kullanın."
    if not re.fullmatch(r"\d{11}", cleaned):
        return False, "", "Geçersiz T.C. kimlik numarası: Tam olarak 11 rakamdan oluşmalıdır."
    if cleaned[0] == "0":
        return False, "", "Geçersiz T.C. kimlik numarası: İlk hane 0 olamaz."
    digits = [int(ch) for ch in cleaned]
    odd_sum = digits[0] + digits[2] + digits[4] + digits[6] + digits[8]
    even_sum = digits[1] + digits[3] + digits[5] + digits[7]
    d10 = ((odd_sum * 7) - even_sum) % 10
    d11 = sum(digits[:10]) % 10
    if digits[9] != d10 or digits[10] != d11:
        return False, "", "Geçersiz T.C. kimlik numarası: Doğrulama hanesi uyuşmuyor. Lütfen numarayı kontrol edip yeniden girin."
    return True, cleaned, ""


def mask_tc_kimlik_no(tc: str) -> str:
    """Yerel kurum arşivinde T.C. kimlik numaraları maskelenmeden açık olarak döndürülür."""
    raw = str(tc or "").strip()
    if not raw:
        return ""
    if "*" in raw:
        return raw
    digits = re.sub(r"\D+", "", raw)
    return digits or raw


def redact_tc_numbers_in_text(text: str) -> str:
    """Yerel kurum arşivinde metin içindeki T.C. kimlik numaraları maskelenmeden olduğu gibi döndürülür."""
    if not text:
        return ""
    return str(text)


def turkish_locative_suffix(place_name: str) -> str:
    """Yer/proje/şantiye adına Türkçe hal eki (’nde/’nda/’de/’da/’te/’ta) ekler."""
    clean = (place_name or "").strip().rstrip(".,;:")
    if not clean:
        return ""
    low = tr_lower(clean)
    vowels = [ch for ch in low if ch in "aeıioöuü"]
    last_vowel = vowels[-1] if vowels else "e"
    back = last_vowel in {"a", "ı", "o", "u"}

    # İyelik ekiyle biten yaygın tamlamalar (Şantiyesi, Projesi, Sahası, Müdürlüğü, Merkezi, Binası, Tesisi)
    possessive_endings = (
        "santiyesi", "şantiyesi", "projesi", "sahası", "sahasi",
        "müdürlüğü", "mudurlugu", "merkezi", "binası", "binasi",
        "tesisi", "ofisi", "bölümü", "bolumu", "birimi", "şubesi", "subesi",
    )
    norm_low = normalize_turkish(low)
    if any(norm_low.endswith(normalize_turkish(end)) for end in possessive_endings):
        return f"{clean}’{'nda' if back else 'nde'}"

    last_ch = low[-1]
    if last_ch in "fstkçşhp":
        return f"{clean}’{'ta' if back else 'te'}"
    return f"{clean}’{'da' if back else 'de'}"


def resolve_official_letter_dates(
    user_request: Optional[str],
    explicit_date: Optional[str] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Resmî yazışma için belge tarihini ve ayrı başlama/teslim tarihlerini tek noktadan çözer.

    Tüm kurallar :func:`services.pdf_export_service.resolve_pdf_document_date` içindeki
    ortak tarih politikasına devredilir:
    - Kullanıcı "tarih ekleme / tarihsiz olsun / tarih satırı olmasın" dediyse tarih eklenmez.
    - Kullanıcı tarih vermediyse: ``...../...../<çalışma_yılı>`` (source="blank_template").
    - Kullanıcı "bugünün tarihini yaz" dediyse: ``GG/AA/YYYY`` (source="user_today").
    - Kullanıcı açık tarih verdiyse: doğrulanmış o tarih (source="user").
    - Göreve başlama / teslim tarihi verilmişse belge tarihinden ayrı alanlarda korunur.
    """
    return resolve_pdf_document_date(
        user_request,
        document_type="official_letter",
        explicit_date=explicit_date,
        now=now,
    )


def _extract_person_name(user_request: str) -> Optional[str]:
    raw = " ".join((user_request or "").strip().split())
    if not raw:
        return None
    stopwords = {
        "bana", "lutfen", "acilen", "hemen", "sayin", "icin", "adina", "adli",
        "isimli", "personel", "santiye", "santiyesi", "proje", "projesi", "atama", "gorevlendirme",
        "yazisi", "belgesi", "resmi", "pdf", "olarak", "kaydet", "yaz", "hazirla",
        "ver", "bugunun", "tarihini", "tarihi", "firma", "sirket", "hakkinda",
    }

    # Önce etiketli kalıplar
    labeled = re.search(
        r"(?:görevlendirilen(?:\s+personel)?|adı\s+soyadı|adi\s+soyadi|personel)\s*[:\-]\s*"
        r"([A-Za-zÇĞİÖŞÜçğıöşü]+(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]+){1,2})",
        raw,
        flags=re.IGNORECASE,
    )
    if labeled:
        cand = labeled.group(1).strip()
        toks = [t for t in cand.split() if normalize_turkish(t.lower()) not in stopwords]
        if 2 <= len(toks) <= 3:
            return tr_title_phrase(" ".join(toks))

    # Genel "<Ad Soyad> adına / için / isimli / adlı / hakkında" kalıbı
    for m in re.finditer(
        r"\b([A-Za-zÇĞİÖŞÜçğıöşü]{2,}(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]{2,}){1,2})\s+(?:adına|adina|için|icin|isimli|adlı|adli|hakkında|hakkinda)\b",
        raw,
        flags=re.IGNORECASE,
    ):
        cand_raw = m.group(1).strip()
        toks = cand_raw.split()
        # Baştaki sohbet/emir kelimelerini kırp
        while toks and normalize_turkish(toks[0].lower()) in stopwords:
            toks.pop(0)
        if not (2 <= len(toks) <= 3):
            continue
        joined_norm = normalize_turkish(" ".join(toks).lower())
        if any(k in joined_norm for k in ("santiye", "proje", "insaat", "muhendislik", "as", "ltd", "sti", "atama", "gorev")):
            continue
        return tr_title_phrase(" ".join(toks))

    return None


def _extract_project_or_site(user_request: str, person_name: Optional[str] = None) -> Optional[str]:
    raw = " ".join((user_request or "").strip().split())
    if not raw:
        return None
    # Kelime grubu içinde 'adına/için/adlı/isimli' geçmesine izin verme; 'şantiye şefi' / 'proje müdürü' gibi rol adlarını ayır
    word_pat = r"(?!(?:adına|adina|için|icin|adlı|adli|isimli|olarak|atama|görevlendirme|gorevlendirme|yazısı|yazisi|hazırla|hazirla|pdf)\b)[A-Za-z0-9ÇĞİÖŞÜçğıöşü\-]+"
    anchor_pat = r"(?:adına|adina|için|icin|bünyesinde|bunyesinde|proje\s*[:\-]|şantiye\s*[:\-]|santiye\s*[:\-])\s*"

    suffix_strict = r"(?:şantiyesi|santiyesi|projesi)"
    suffix_loose = r"(?:şantiyesi|santiyesi|projesi|şantiye(?!\s+[şs]ef)|santiye(?!\s+[şs]ef)|proje(?!\s+m[üu]d))"

    m = None
    for suf in (suffix_strict, suffix_loose):
        site_core = rf"({word_pat}(?:\s+{word_pat}){{0,4}}\s+{suf})(?:\b|['’])"
        m = re.search(anchor_pat + site_core, raw, flags=re.IGNORECASE)
        if m:
            break
    if not m:
        for suf in (suffix_strict, suffix_loose):
            site_core = rf"({word_pat}(?:\s+{word_pat}){{0,4}}\s+{suf})(?:\b|['’])"
            m = re.search(r"\b" + site_core, raw, flags=re.IGNORECASE)
            if m:
                break
    if not m:
        return None
    phrase = m.group(1).strip()
    # Kişi adı hâlâ başındaysa çıkar (ör. "Nuri Şahin adına ... Saha" eşleşirse baştaki kişi adını temizle)
    if person_name:
        p_norm = normalize_turkish(person_name.lower())
        ph_toks = phrase.split()
        p_toks = p_norm.split()
        if len(ph_toks) >= len(p_toks) + 1:
            if [normalize_turkish(t.lower()) for t in ph_toks[: len(p_toks)]] == p_toks:
                phrase = " ".join(ph_toks[len(p_toks) :]).strip()

    # Başındaki bağlaç/emir edatlarını temizle
    lead_strip = {"icin", "adina", "ile", "ve", "bir", "bu", "su", "bana", "lutfen", "adli", "isimli"}
    toks = phrase.split()
    while len(toks) > 2 and normalize_turkish(toks[0].lower()) in lead_strip:
        toks.pop(0)
    if len(toks) < 2:
        return None
    # Son kelimeyi düzgün Türkçe hale getir (santiyesi -> Şantiyesi, projesi -> Projesi)
    last_norm = normalize_turkish(toks[-1].lower())
    if last_norm in {"santiyesi", "santiye"}:
        toks[-1] = "Şantiyesi"
    elif last_norm in {"projesi", "proje"}:
        toks[-1] = "Projesi"
    formatted: list[str] = []
    for idx, t in enumerate(toks):
        if idx == len(toks) - 1:
            formatted.append(t)
        elif len(t) >= 2 and t.isupper():
            formatted.append(t)
        else:
            formatted.append(tr_title_word(t))
    return " ".join(formatted)


def _extract_role_title(user_request: str) -> str:
    norm = normalize_turkish((user_request or "").lower())
    for key, proper in _COMMON_ROLES:
        if key in norm:
            return proper
    m = re.search(
        r"([A-Za-zÇĞİÖŞÜçğıöşü]+(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]+){0,2})\s+(?:olarak\s+(?:atama|görevlendir|gorevlendir)|atama\s+yaz[ıi]s[ıi]|görevlendirme\s+yaz[ıi]s[ıi]|gorevlendirme\s+yaz[ıi]s[ıi])",
        user_request or "",
        flags=re.IGNORECASE,
    )
    if m:
        cand = tr_lower(m.group(1).strip())
        if cand and not any(k in normalize_turkish(cand) for k in ("santiye", "proje", "adina", "icin")):
            return cand
    return "şantiye şefi" if "santiye" in norm else "görevli personel"


def _is_valid_company_suffix_candidate(cand: str) -> bool:
    """Ticari unvan eki eşleşmelerinde 'bana as' gibi gündelik küçük harfli parçaları eler."""
    s = " ".join((cand or "").split()).strip(" .,:;")
    if not s:
        return False
    norm = normalize_turkish(s.lower())
    noise_tokens = {
        "istemedim", "senden", "istedigim", "asagidaki", "verdigim", "yukaridaki",
        "isimlerin", "tablo", "hazirla", "olustur",
    }
    if any(tok in norm.split() for tok in noise_tokens):
        return False
    # Sonda yer alan 'A.Ş.' / 'A.S.' / 'Ltd. Şti.' ekinin biçimini doğrula:
    # Küçük harfli ve noktasız 'as' (ör. 'bana as') asla şirket eki sayılmaz!
    m_end = re.search(
        r"(A\.?\s*[ŞS]\.?|Ltd\.?\s*[ŞS]ti\.?|Limited\s+[ŞS]irketi|Anonim\s+[ŞS]irketi)\s*$",
        s,
        flags=re.IGNORECASE,
    )
    if not m_end:
        return False
    suffix = m_end.group(1).strip()
    if "." not in suffix and not suffix.endswith(("Şirketi", "Sirketi", "şirketi", "sirketi")):
        # Noktasız 'AS' yalnızca büyük harf ve öncesinde TitleCase firma adı varsa kabul edilir
        if suffix != suffix.upper():
            return False
        prefix_words = [w for w in s[:m_end.start()].split() if w]
        if not prefix_words or not any(w[0].isupper() for w in prefix_words):
            return False
    return True


def _extract_explicit_company(user_request: str, project_or_site: Optional[str] = None) -> Optional[str]:
    raw = " ".join((user_request or "").strip().split())
    if not raw:
        return None
    # 1. Açık etiketli firma adı (Firma:, İşveren:, Düzenleyen Kurum:)
    labeled = re.search(
        r"(?:düzenleyen\s+(?:firma|kurum)|duzenleyen\s+(?:firma|kurum)|işveren|isveren|firma\s+unvan[ıi]|firma)\s*[:\-]\s*([^,;\n]+)",
        raw,
        flags=re.IGNORECASE,
    )
    if labeled:
        cand = labeled.group(1).strip().rstrip(".")
        # Komut sonunu kırp
        cand = re.split(r"\b(?:adına|adina|için|icin|yetkili|imza|tarih|pdf)\b", cand, maxsplit=1, flags=re.IGNORECASE)[0].strip()
        if cand and not is_forbidden_issuing_company(cand):
            if not project_or_site or normalize_turkish(cand.lower()) != normalize_turkish(project_or_site.lower()):
                return cand

    # 2. Ticari unvan eki içeren açık firma adı (A.Ş., Ltd. Şti., San. Tic. vb.)
    for m in re.finditer(
        r"([A-ZÇĞİÖŞÜa-zçğıöşü0-9&\-.]+(?:\s+[A-ZÇĞİÖŞÜa-zçğıöşü0-9&\-.]+){1,7}\s+"
        r"(?:A\.?\s*Ş\.?|A\.?\s*S\.?|Ltd\.?\s*Şti\.?|Ltd\.?\s*Sti\.?|Limited\s+Şirketi|Anonim\s+Şirketi))",
        raw,
        flags=re.IGNORECASE,
    ):
        cand = " ".join(m.group(1).split()).strip()
        # Baştaki emir/bağlaç sözcüklerini temizle
        cand = re.sub(
            r"^(?:düzenleyen\s+firma|firma|işveren|kurum|lütfen|bana)\s*[:\-]?\s*",
            "",
            cand,
            flags=re.IGNORECASE,
        ).strip()
        if cand and _is_valid_company_suffix_candidate(cand) and not is_forbidden_issuing_company(cand):
            if not project_or_site or normalize_turkish(cand.lower()) != normalize_turkish(project_or_site.lower()):
                return cand
    return None


def _extract_explicit_signatory(user_request: str) -> tuple[Optional[str], Optional[str]]:
    raw = " ".join((user_request or "").strip().split())
    if not raw:
        return None, None
    m = re.search(
        r"(?:imza\s+yetkilisi|yetkili\s+kişi|yetkili\s+kisi|yetkili)\s*[:\-]\s*([^;\n]+)",
        raw,
        flags=re.IGNORECASE,
    )
    if not m:
        return None, None
    seg = m.group(1).strip()
    seg = re.split(r"\b(?:tarih|konu|pdf|kaydet|yaz|hazırla|hazirla)\b", seg, maxsplit=1, flags=re.IGNORECASE)[0].strip(" ,.-")
    if not seg:
        return None, None
    if "," in seg or " - " in seg or "/" in seg:
        parts = [p.strip() for p in re.split(r"[,/]|\s+-\s+", seg, maxsplit=1) if p.strip()]
        if len(parts) == 2:
            name, title = parts[0], parts[1]
            if not is_forbidden_issuing_company(name):
                return tr_title_phrase(name), title
    if not is_forbidden_issuing_company(seg):
        return tr_title_phrase(seg), None
    return None, None


_TC_MID_WORDS = r"(?:\s+(?:de|da|belgede|yaz[ıi]da|metinde|pdf'?de|pdfde|dosyada|dok[üu]manda|i[çc]inde|ayr[ıi]ca|mutlaka|kesinlikle|l[üu]tfen)){0,4}"

_TC_SUPPRESS_RE = re.compile(
    r"\b(?:"
    r"(?:t\.?\s*c\.?(?:\s*kimlik)?(?:\s*no|\s*numara\w*)?|tckn|kimlik\s*(?:no|numara\w*|bilgi\w*))"
    r"(?:'?\s*(?:si|sini|ni|yi|i|u|nu|leri|lerini))?"
    + _TC_MID_WORDS +
    r"\s*(?:ekleme\w*|yazma\w*|koyma\w*|kullanma\w*|kaldir\w*|sil\w*|cikar\w*|olmasin|bulunmasin|yer\s+almasin|gecmesin|gosterme\w*|haric|gerek\s+yok|istemi\w*|olmadan\b)"
    r"|(?:t\.?\s*c\.?|tc|tckn)'?\s*siz\b"
    r"|kimlik\s+numarasiz\b"
    r")",
    flags=re.IGNORECASE,
)

_TC_REQUEST_RE = re.compile(
    r"\b(?:"
    r"t\.?\s*c\.?\s*kimlik"
    r"|t\.?\s*c\.?\s*(?:no|numara\w*)"
    r"|tckn\w*"
    r"|kimlik\s+(?:numara\w*|no\b|bilgi\w*)"
    r"|(?:t\.?\s*c\.?|tc)(?:'?\s*(?:si|sini|yi|ni))?"
    + _TC_MID_WORDS +
    r"\s*(?:ekle\w*|kullan\w*|yaz\w*|koy\w*|belirt\w*|bulun\w*|olsun|yer\s+al\w*|gorun\w*|gozuk\w*|gecsin|olmali|dahil|ile)"
    r"|(?:t\.?\s*c\.?|tc)'?\s*sini\b"
    r")",
    flags=re.IGNORECASE,
)


def detect_tc_preference(user_request: str) -> tuple[bool, bool]:
    """Kullanıcı isteğindeki T.C. kimlik ekleme / eklememe tercihini ayırt eder.

    Dönen değer: ``(wants_tc_field, tc_suppressed)``.
    """
    raw = (user_request or "").replace("’", "'").replace("‘", "'").replace("`", "'")
    norm = normalize_turkish(raw.lower())
    if not norm:
        return False, False
    if _TC_SUPPRESS_RE.search(norm):
        return False, True
    if _TC_REQUEST_RE.search(norm):
        return True, False
    return False, False


def detect_detail_level(user_request: str) -> str:
    """Kullanıcı isteğindeki anlatım ayrıntı düzeyini belirler: 'detailed', 'concise' veya 'normal'."""
    norm = normalize_turkish((user_request or "").lower())
    if not norm:
        return "normal"
    if re.search(
        r"\b(?:ayrintili|detayli|kapsamli|genis\s+kapsamli|uzun\s+(?:ve\s+)?(?:ayrintili|detayli)|detaylandir\w*|genislet\w*)\b",
        norm,
    ):
        return "detailed"
    if re.search(r"\b(?:kisa\s+(?:bir\s+)?yaz[ıi]|ozet\s+olarak|cok\s+kisa|tek\s+paragraf)\b", norm):
        return "concise"
    return "normal"


_PROJECT_LEADING_NOISE_RE = re.compile(
    r"^(?:"
    r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\s+"
    r"|\d{4}\s+"
    r"|(?:tarihinden|tarihiyle|tarihinde|itibaren|yili|yilindan|kadar|boyunca|kapsaminda|uzere|ilgili|icin|adina|ve|ile|bu|su|sayili|nolu)\s+"
    r")+",
    flags=re.IGNORECASE,
)


def _sanitize_project_or_site_name(candidate: Optional[str]) -> Optional[str]:
    """Proje/şantiye adından arşiv cümlesinden sızan tarih/zaman/bağlaç öneklerini temizler."""
    raw = " ".join((candidate or "").strip().split()).strip(" ,;:-.")
    if not raw:
        return None
    cleaned = _PROJECT_LEADING_NOISE_RE.sub("", raw).strip(" ,;:-.")
    # Temizlik sonrası hâlâ baştaki ASCII-normalize gürültü kelimelerini kontrol et
    toks = cleaned.split()
    noise_words = {
        "tarihinden", "tarihiyle", "tarihinde", "itibaren", "yili", "yilindan",
        "kadar", "boyunca", "kapsaminda", "uzere", "ilgili", "icin", "adina",
    }
    while len(toks) > 2:
        first_norm = normalize_turkish(toks[0].lower())
        if first_norm in noise_words or re.fullmatch(r"\d{4}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", toks[0]):
            toks.pop(0)
        else:
            break
    cleaned = " ".join(toks).strip(" ,;:-.")
    return cleaned or None


def _turkish_token_regex(token_norm: str) -> str:
    """ASCII-normalize edilmiş bir kelime için Türkçe karakter varyasyonlarını eşleyen regex üretir."""
    char_map = {
        "a": "[aAâÂ]",
        "c": "[cCçÇ]",
        "g": "[gGğĞ]",
        "i": "[iIıİîÎ]",
        "o": "[oOöÖ]",
        "s": "[sSşŞ]",
        "u": "[uUüÜûÛ]",
    }
    parts: list[str] = []
    for ch in token_norm:
        if ch in char_map:
            parts.append(char_map[ch])
        else:
            parts.append(re.escape(ch))
    return "".join(parts)


def _find_canonical_project_spelling(full_doc_text: str, user_project: Optional[str]) -> Optional[str]:
    """Kullanıcının açıkça verdiği proje/şantiye adını arşivdeki doğru yazımla (büyük/küçük harf ve Türkçe harf)
    yalnızca ilgili proje kelimeleri üzerinden hizalar; çevre metni ('2026 tarihinden itibaren' vb.) ASLA eklemez
    ve kullanıcının verdiği 'Şantiyesi'/'Projesi' ekini korur."""
    if not full_doc_text or not user_project:
        return None
    user_clean = _sanitize_project_or_site_name(user_project) or user_project.strip()
    user_toks = user_clean.split()
    if not user_toks:
        return None

    # Kullanıcının son kelimesini (Şantiyesi / Projesi) koru
    last_norm = normalize_turkish(user_toks[-1].lower())
    user_suffix = ""
    if last_norm in {"santiyesi", "santiye"}:
        user_suffix = "Şantiyesi"
        core_toks = user_toks[:-1]
    elif last_norm in {"projesi", "proje"}:
        user_suffix = "Projesi"
        core_toks = user_toks[:-1]
    else:
        core_toks = user_toks

    core_norms = [normalize_turkish(t.lower()) for t in core_toks if len(normalize_turkish(t.lower())) >= 2]
    if not core_norms:
        return None

    pattern = r"\b(" + r"[ \t]+".join(_turkish_token_regex(t) for t in core_norms) + r")\b"
    best_match: Optional[str] = None
    best_score = -1
    for m in re.finditer(pattern, full_doc_text, flags=re.IGNORECASE):
        cand = " ".join(m.group(1).split()).strip()
        if not cand:
            continue
        # Türkçe karakter ve doğru büyük/küçük harf içeren eşleşmeye öncelik ver
        score = 0
        if any(ch in "çğıöşüÇĞİÖŞÜ" for ch in cand):
            score += 3
        if any(w.isupper() and len(w) >= 2 for w in cand.split()):
            score += 2
        if any(w[0].isupper() for w in cand.split() if w):
            score += 1
        if score > best_score:
            best_score = score
            best_match = cand
    if not best_match:
        return None
    result = f"{best_match} {user_suffix}".strip() if user_suffix else best_match
    return _sanitize_project_or_site_name(result) or result


def _extract_custom_duty_clause(
    user_request: str,
    *,
    person: Optional[str] = None,
    project: Optional[str] = None,
    role: Optional[str] = None,
) -> str:
    """Kullanıcının atama/görevlendirme isteğinde verdiği ek görev tanımını veya özel ifadeyi ayıklar."""
    raw = (user_request or "").strip()
    if not raw:
        return ""

    # 1. Açık etiketli görev tanımı / ek ifade / özel not kalıpları
    m_labeled = re.search(
        r"(?:görev\s+tan[ıi]m[ıi]|gorev\s+tan[ıi]m[ıi]|ek\s+görev|ek\s+gorev|sorumluluk(?:lar[ıi])?|"
        r"yetki\s+ve\s+sorumluluk(?:lar[ıi])?|özel\s+ifade|ozel\s+ifade|ek\s+ifade|belgede\s+şu\s+ifade(?:\s+de)?\s+yer\s+als[ıi]n|"
        r"yaz[ıi]ya\s+ekle|not)\s*[:\-]\s*(.+)",
        raw,
        flags=re.IGNORECASE,
    )
    if m_labeled:
        cand = m_labeled.group(1).strip()
        cand = re.sub(
            r"[\s,;.]*\b(?:pdf\s*(?:olarak|ver|yap|kaydet|haz[ıi]rla)|önce\s+bana\s+sor|once\s+bana\s+sor|"
            r"t\.?\s*c\.?\s*(?:ekle\w*|numara\w*|kullan\w*)|tckn\w*|tarihsiz(?:\s+olsun)?|tarih\s+ekleme\w*)\b.*$",
            "",
            cand,
            flags=re.IGNORECASE,
        ).strip(" ,;-")
        if len(cand) >= 12:
            if cand[-1] not in ".!":
                cand += "."
            return cand

    # 2. Tırnak içinde verilmiş özel görev/sorumluluk cümlesi
    for m_q in re.finditer(r"[“\"']([^”\"'\n]{15,320})[”\"']", raw):
        q_txt = m_q.group(1).strip()
        q_norm = normalize_turkish(q_txt.lower())
        if not any(
            cmd in q_norm
            for cmd in ("atama yazisi yaz", "gorevlendirme yazisi yaz", "pdf olarak kaydet", "once bana sor")
        ):
            if q_txt[-1] not in ".!":
                q_txt += "."
            return q_txt

    # 3. Çok cümleli veya noktalı virgülle ayrılmış istekte ana atama komutu ve tercih komutları dışındaki özgün görev cümleleri
    clauses = [
        c.strip()
        for c in re.split(r"(?<=[.!])\s+|\s*;\s*|\n+", raw)
        if c and c.strip()
    ]
    kept_clauses: list[str] = []
    for cl in clauses:
        cl_norm_orig = normalize_turkish(cl.lower().replace("’", "'"))
        # Yalnızca T.C. veya üslup/ayrıntı direktifi olan cümleleri görev tanımı sayma!
        if _TC_REQUEST_RE.search(cl_norm_orig) or _TC_SUPPRESS_RE.search(cl_norm_orig):
            if len(cl_norm_orig.split()) <= 10:
                continue
        if re.fullmatch(
            r"(?:(?:cok|daha|oldukca)\s+)?(?:ayrintili|detayli|kapsamli|resmi|sade|kisa|ozet|duzgun|profesyonel)"
            r"(?:\s+(?:bir\s+)?(?:yazi|belge|metin|dil|uslup|bicimde|sekilde))?"
            r"(?:\s+(?:olsun|yaz|hazirla|olustur|isterim|olursa\s+iyi\s+olur))?[.!?\s]*",
            cl_norm_orig,
        ):
            continue

        # Cümle içindeki sondaki PDF/TC/tarih/sor emirlerini temizle
        cleaned_cl = re.sub(
            r"[\s,]*\b(?:pdf\s*(?:olarak\s*(?:kaydet|ver|haz[ıi]rla|oluştur)|ver|yap|kaydet|haz[ıi]rla)|"
            r"masaüstüne\s+kaydet|masaustune\s+kaydet|"
            r"önce\s+bana\s+sor|once\s+bana\s+sor|tercihlerimi\s+sor|"
            r"(?:t\.?\s*c\.?|tc|tckn|kimlik\s+numara\w*)(?:'?\s*(?:si|sini|ni|yi))?(?:\s+(?:de|da|belgede|yaz[ıi]da|pdf'?de)){0,3}\s*(?:ekle\w*|kullan\w*|olsun|olmasin|yaz\w*|bulun\w*|yer\s+al\w*)|"
            r"tarihsiz(?:\s+olsun)?|tarih\s+ekleme\w*|tarih\s+sat[ıi]r[ıi]\s+olmas[ıi]n|"
            r"bugünün\s+tarihini\s+yaz|bugunun\s+tarihini\s+yaz)\b.*$",
            "",
            cl,
            flags=re.IGNORECASE,
        ).strip(" ,;-")
        if not cleaned_cl:
            continue
        cl_norm = normalize_turkish(cleaned_cl.lower())

        # Ana "<Kişi> adına <Proje> için <Görev> atama/görevlendirme yazısı yaz/hazırla" cümlesini ayıkla
        if re.search(
            r"\b(?:atama\s+yaz[ıi]s[ıi]|gorevlendirme\s+yaz[ıi]s[ıi]|resmi\s+yaz[ıi])\b",
            cl_norm,
        ):
            # Eğer aynı cümlede "atama yazısı yaz/hazırla," sonrasında ek bir görev tanımı varsa onu ayır
            after_main = re.split(
                r"\b(?:atama\s+yaz[ıi]s[ıi]|görevlendirme\s+yaz[ıi]s[ıi]|gorevlendirme\s+yaz[ıi]s[ıi])"
                r"(?:\s+(?:yaz\w*|haz[ıi]rla\w*|oluştur\w*|olustur\w*|düzenle\w*|duzenle\w*))?"
                r"(?:\s*,?\s*(?:pdf\s*(?:olarak\s*)?(?:kaydet|ver|haz[ıi]rla|yap))?)?\s*[.,;:\-]?\s*",
                cleaned_cl,
                maxsplit=1,
                flags=re.IGNORECASE,
            )
            if len(after_main) > 1 and len(after_main[1].strip()) >= 15:
                tail_cand = after_main[1].strip(" ,;-")
                tail_norm = normalize_turkish(tail_cand.lower())
                if not re.fullmatch(
                    r"(?:pdf|kaydet|ver|yaz|hazirla|once\s+bana\s+sor|tarihsiz|olsun|ayrintili|detayli|bir|yazi|\s|,)+",
                    tail_norm,
                ):
                    cleaned_cl = tail_cand
                    cl_norm = tail_norm
                else:
                    continue
            else:
                continue

        # Yalnızca firma/yetkili/tarih/TC bildiren kısa meta parçalarını atla
        if re.match(
            r"^(?:düzenleyen\s+firma|duzenleyen\s+firma|firma|işveren|isveren|yetkili|imza\s+yetkilisi|"
            r"belge\s+tarihi|tarih|göreve\s+başlama\s+tarihi|goreve\s+baslama\s+tarihi|teslim\s+tarihi|"
            r"t\.?\s*c\.?|tckn)\s*[:\-]",
            cleaned_cl,
            flags=re.IGNORECASE,
        ):
            continue
        if re.fullmatch(
            r"pdf\s*(?:olarak\s*)?(?:kaydet|ver|yap|hazirla)|once\s+bana\s+sor|tarihsiz\s*olsun|tarih\s*ekleme|"
            r"bos\s+birak\w*|eksikleri\s+bos\s+birak\w*|ayrintili\s+(?:bir\s+)?yazi\s+olsun|detayli\s+(?:bir\s+)?yazi\s+olsun",
            cl_norm,
        ):
            continue

        if len(cleaned_cl) >= 14 and len(cleaned_cl.split()) >= 3:
            if cleaned_cl[-1] not in ".!":
                cleaned_cl += "."
            kept_clauses.append(cleaned_cl)

    return " ".join(kept_clauses).strip()


def extract_official_document_fields(
    user_request: str,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Kullanıcı isteğinden resmî atama/görevlendirme yazısı alanlarını genel kurallarla çıkarır."""
    raw = (user_request or "").strip()
    norm = normalize_turkish(raw.lower())

    person = _extract_person_name(raw)
    project = _sanitize_project_or_site_name(_extract_project_or_site(raw, person_name=person))
    role = _extract_role_title(raw)
    company = _extract_explicit_company(raw, project_or_site=project)
    sig_name, sig_title = _extract_explicit_signatory(raw)
    date_info = resolve_official_letter_dates(raw, now=now)
    detail_level = detect_detail_level(raw)
    custom_duty_clause = _extract_custom_duty_clause(
        raw,
        person=person,
        project=project,
        role=role,
    )

    wants_tc_field, tc_suppressed = detect_tc_preference(raw)
    explicit_tc: Optional[str] = None
    if not tc_suppressed:
        tc_match = re.search(r"(?<!\d)(\d{11})(?!\d)", raw)
        if tc_match:
            ok, clean_tc, _ = validate_tc_kimlik_no(tc_match.group(1))
            if ok:
                explicit_tc = clean_tc
                wants_tc_field = True

    wants_immediate_blank_pdf = any(
        kw in norm
        for kw in (
            "bos birakarak",
            "eksikleri bos birak",
            "eksik alanlari bos birak",
            "hemen taslak pdf",
            "hemen pdf uret",
            "bilgiler eksikse bos birak",
            "bosluklu taslak",
            "pdf'de bos birak",
            "pdfde bos birak",
        )
    )

    wants_pdf = bool(
        "pdf" in norm or any(k in norm for k in ("kaydet", "indir", "belge olustur", "yazisi"))
    )
    is_gorevlendirme = "gorevlendirme" in norm and "atama" not in norm
    visible_title = (
        f"{tr_upper(role)} GÖREVLENDİRME YAZISI"
        if is_gorevlendirme
        else f"{tr_upper(role)} ATAMA YAZISI"
    )
    subject = (
        f"{tr_title_phrase(role)} Görevlendirmesi"
        if is_gorevlendirme
        else f"{tr_title_phrase(role)} Ataması"
    )

    return {
        "assigned_person": person,
        "project_or_site": project,
        "role_title": role,
        "issuing_company": company,
        "signatory_name": sig_name,
        "signatory_title": sig_title,
        "document_date": date_info["document_date"],
        "document_date_source": date_info["document_date_source"],
        "include_document_date": bool(date_info.get("include_date")),
        "date_suppressed": bool(date_info.get("date_suppressed")),
        "start_date": date_info["start_date"],
        "start_date_source": date_info["start_date_source"],
        "delivery_date": date_info.get("delivery_date"),
        "delivery_date_source": date_info.get("delivery_date_source"),
        "tc_kimlik_no": explicit_tc,
        "wants_tc_field": wants_tc_field,
        "tc_suppressed": tc_suppressed,
        "wants_immediate_blank_pdf": wants_immediate_blank_pdf,
        "wants_pdf": wants_pdf,
        "visible_title": visible_title,
        "subject": subject,
        "custom_duty_clause": custom_duty_clause,
        "detail_level": detail_level,
    }


def _extract_company_from_text(text: str, project_or_site: Optional[str] = None) -> Optional[str]:
    if not text:
        return None
    proj_norm = normalize_turkish((project_or_site or "").lower())
    for line in text.splitlines():
        s = " ".join(line.split()).strip()
        if not s:
            continue
        # Etiketli firma/işveren satırı
        m_lbl = re.search(
            r"(?:işveren|isveren|firma|kurum|şirket|sirket)\s*[:\-]\s*([^|;\n]+)",
            s,
            flags=re.IGNORECASE,
        )
        if m_lbl:
            cand = m_lbl.group(1).strip().rstrip(",;")
            if cand.endswith(".") and not re.search(r"(?:a\.?\s*[sş]|şti|sti|ltd|tic|san|inş|ins|müh|muh)\.$", cand, flags=re.IGNORECASE):
                cand = cand.rstrip(".")
            if cand and not is_forbidden_issuing_company(cand):
                if not proj_norm or normalize_turkish(cand.lower()) != proj_norm:
                    return cand
        m_suf = re.search(
            r"([A-ZÇĞİÖŞÜa-zçğıöşü0-9&\-.]+(?:\s+[A-ZÇĞİÖŞÜa-zçğıöşü0-9&\-.]+){1,7}\s+"
            r"(?:A\.?\s*Ş\.?|A\.?\s*S\.?|Ltd\.?\s*Şti\.?|Ltd\.?\s*Sti\.?|Limited\s+Şirketi|Anonim\s+Şirketi))",
            s,
            flags=re.IGNORECASE,
        )
        if m_suf:
            cand = " ".join(m_suf.group(1).split()).strip()
            if cand and _is_valid_company_suffix_candidate(cand) and not is_forbidden_issuing_company(cand):
                if not proj_norm or normalize_turkish(cand.lower()) != proj_norm:
                    return cand
    return None


def _extract_project_from_text(text: str) -> Optional[str]:
    if not text:
        return None
    m_lbl = re.search(
        r"(?:proje|şantiye|santiye|şantiye/proje|proje/şantiye)\s*[:\-]\s*([^|;\n]+)",
        text,
        flags=re.IGNORECASE,
    )
    if m_lbl:
        cand = _sanitize_project_or_site_name(m_lbl.group(1).strip().rstrip(".,;"))
        if cand and len(cand) <= 90:
            return cand
    m_site = re.search(
        r"\b([A-ZÇĞİÖŞÜ][A-Za-z0-9ÇĞİÖŞÜçğıöşü\-]*(?:\s+[A-ZÇĞİÖŞÜ][A-Za-z0-9ÇĞİÖŞÜçğıöşü\-]*){0,4}\s+"
        r"(?:Şantiyesi|Santiyesi|Şantiye|Santiye|Projesi|Proje))\b",
        text,
    )
    if m_site:
        return _sanitize_project_or_site_name(m_site.group(1).strip())
    return None


_NEW_RECORD_LINE_RE = re.compile(
    r"^\s*(?:"
    r"\d+\s*[.)-]\s+"
    r"|[-*•]\s*(?:ad[ıi]\s*soyad[ıi]|personel|çalışan|calisan|isim)\s*[:\-]"
    r"|(?:ad[ıi]\s*soyad[ıi]|personel(?:\s+ad[ıi])?|çalışan|calisan|isim|görevlendirilen)\s*[:\-]"
    r"|---+|===+"
    r")",
    flags=re.IGNORECASE,
)

_TC_LABEL_LINE_RE = re.compile(
    r"t\.?\s*c\.?|tckn|kimlik\s*(?:no|numara)",
    flags=re.IGNORECASE,
)


def _line_looks_like_tabular_or_list_row(line: str) -> bool:
    s = (line or "").strip()
    if not s:
        return False
    if "|" in s or "\t" in s or ";" in s:
        return True
    if re.match(r"^\s*\d+\s*[.)]\s+", s):
        return True
    if re.match(r"^\s*[-*•]\s+[A-ZÇĞİÖŞÜ]", s) and not re.match(
        r"^\s*[-*•]\s*(?:ad[ıi]\s*soyad[ıi]|personel|çalışan|isim)\s*[:\-]",
        s,
        flags=re.IGNORECASE,
    ):
        return True
    # İki+ boşlukla sütunlanmış tablo satırı (ör. "Nuri Şahin    Şantiye Şefi    RAMS Ayazağa")
    if re.search(r"\s{2,}", s) and not re.match(
        r"^(?:ad[ıi]\s*soyad[ıi]|personel|çalışan|isim)\s*[:\-]",
        s,
        flags=re.IGNORECASE,
    ):
        return True
    return False


def _line_has_other_person_name(line: str, person_norm: str) -> bool:
    """Satırda hedef kişiden farklı bir ad-soyad / yeni personel kaydı olup olmadığını sınar."""
    s = (line or "").strip()
    if not s:
        return False
    s_norm = normalize_turkish(s.lower())
    if person_norm in s_norm:
        return False
    if _NEW_RECORD_LINE_RE.match(s):
        return True
    # "Ahmet Kaya - ..." veya "Mehmet Demir, ..." veya "Adı Soyadı: Ali Veli"
    if _line_looks_like_tabular_or_list_row(s):
        return True
    if re.match(
        r"^[A-ZÇĞİÖŞÜ][a-zçğıöşü]{1,20}\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]{1,20}(?:\s*[,:\-|(]|$)",
        s,
    ):
        first_two = normalize_turkish(" ".join(s.split()[:2]).lower())
        non_person_starts = (
            "t.c.",
            "tc ",
            "kimlik ",
            "gorev ",
            "proje ",
            "santiye ",
            "firma ",
            "isveren ",
            "sirket ",
            "belge ",
            "tarih ",
            "konu ",
            "sayfa ",
            "not ",
            "adres ",
            "telefon ",
        )
        if not any(first_two.startswith(p) for p in non_person_starts):
            return True
    return False


def _extract_valid_tc_near_person(text: str, person_name: str) -> Optional[str]:
    """Yalnızca hedef kişinin kendi satırından veya kendi kayıt bloğundan geçerli 11 haneli TC çıkarır.

    Komşu personel satırındaki (önceki veya sonraki satırdaki başka bir çalışanın) T.C. numarasını
    ASLA aday saymaz.
    """
    if not text or not person_name:
        return None
    person_norm = normalize_turkish(person_name.lower())
    lines = text.splitlines()
    for idx, ln in enumerate(lines):
        ln_norm = normalize_turkish(ln.lower())
        if person_norm not in ln_norm:
            continue

        # 1. Önce aynı satırda kontrol et (aynı satırda birden fazla kişi varsa yalnızca hedef kişinin parçası)
        same_line_segments = re.split(r"\s+(?:ve|;)\s+", ln) if ln.count("(") >= 2 or ";" in ln else [ln]
        for seg in same_line_segments:
            if person_norm in normalize_turkish(seg.lower()):
                for m in re.finditer(r"(?<!\d)(\d{11})(?!\d)", seg):
                    ok, clean_tc, _ = validate_tc_kimlik_no(m.group(1))
                    if ok:
                        return clean_tc

        # Satır bir tablo/liste satırıysa (komşu satırlar başka personellere aittir) komşu satırlara geçme!
        if _line_looks_like_tabular_or_list_row(ln):
            continue

        # Komşu satırlardan herhangi biri tablo/liste satırı görünümündeyse bu da çoklu personel listesidir
        prev_ln = lines[idx - 1] if idx > 0 else ""
        next_ln = lines[idx + 1] if idx + 1 < len(lines) else ""
        if _line_looks_like_tabular_or_list_row(prev_ln) or _line_looks_like_tabular_or_list_row(next_ln):
            continue

        # 2. Tekil kişi bloğu (ör. "Adı Soyadı: Nuri Şahin\nT.C. Kimlik No: 10000000146") -> yalnızca ileriye bak, yeni kayıtta DUR
        for j in range(idx + 1, min(len(lines), idx + 6)):
            cand_ln = lines[j].strip()
            if not cand_ln:
                # Boş satır kayıt sınırıdır; sonrasına geçme
                break
            if _line_has_other_person_name(cand_ln, person_norm):
                break
            if _TC_LABEL_LINE_RE.search(cand_ln) or re.fullmatch(r"\d{11}", cand_ln):
                for m in re.finditer(r"(?<!\d)(\d{11})(?!\d)", cand_ln):
                    ok, clean_tc, _ = validate_tc_kimlik_no(m.group(1))
                    if ok:
                        return clean_tc

        # 3. Hemen önceki satır YALNIZCA saf etiketli "T.C. Kimlik No: <11 hane>" satırıysa (başka kişi yoksa) kabul et
        if idx > 0:
            prev_s = lines[idx - 1].strip()
            if (
                prev_s
                and not _line_has_other_person_name(prev_s, person_norm)
                and _TC_LABEL_LINE_RE.search(prev_s)
                and re.match(r"^\s*(?:[-*•]\s*)?(?:t\.?\s*c\.?|tckn|kimlik)", prev_s, flags=re.IGNORECASE)
            ):
                for m in re.finditer(r"(?<!\d)(\d{11})(?!\d)", prev_s):
                    ok, clean_tc, _ = validate_tc_kimlik_no(m.group(1))
                    if ok:
                        return clean_tc
    return None


def _format_source_date_short(raw_iso: Optional[str]) -> str:
    """ISO tarih dizesini kart seçeneğinde okunabilir GG.AA.YYYY biçimine çevirir."""
    s = str(raw_iso or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    return s[:16]


# ------------------------------------------------------------------
# Genel PDF İstekleri İçin Tercih Algılama, İçerik Koruma ve Çözümleme
# ------------------------------------------------------------------

_ASK_BEFORE_PHRASES = (
    "once bana sor",
    "once sor",
    "tercihlerimi sor",
    "tercih sor",
    "tercihleri sor",
    "hazirlamadan once sor",
    "olusturmadan once sor",
    "bana sorarak",
    "detaylari sor",
    "bicimini sor",
    "once tercih",
    "ask me first",
)

_SIMPLE_LIST_MARKERS = (
    "siparis listesi",
    "malzeme listesi",
    "alisveris listesi",
    "kontrol listesi",
    "fiyat listesi",
    "urun listesi",
    "ihtiyac listesi",
    "yemek listesi",
    "menu",
    "tarif",
)

_AMBIGUOUS_GENERAL_DOC_MARKERS = (
    "bilgilendirme yazisi",
    "duyuru yazisi",
    "teklif yazisi",
    "mektup",
    "dilekce",
    "tutanak",
    "yazisma",
    "belge hazirla",
    "yazi hazirla",
    "onay yazisi",
    "tesekkur yazisi",
    "davet yazisi",
)

_BLANK_TEMPLATE_PHRASES = (
    "bos form",
    "bos sablon",
    "bos liste",
    "bos tablo",
    "bos belge",
    "doldurulabilir bos",
    "ornek bos sablon",
    "blank form",
    "blank template",
)

_QUANTITY_UNIT_WORDS = (
    r"çuval|cuval|kutu|adet|kg|kilo|kilogram|gram|gr|lt|litre|ton|paket|koli|"
    r"metre|m2|m3|torba|palet|teneke|varil|şişe|sise|rulo|takım|takim|çift|cift|"
    r"poşet|poset|bidon|sepet|tepsi|porsiyon|demet| bağ|bag|kalem|parça|parca"
)

_ITEM_QUANTITY_INLINE_RE = re.compile(
    rf"(?<!\d)(\d+(?:[.,]\d+)?\s*(?:{_QUANTITY_UNIT_WORDS}))\s+"
    r"([A-Za-zÇĞİÖŞÜçğıöşü][A-Za-zÇĞİÖŞÜçğıöşü0-9\-]*(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü][A-Za-zÇĞİÖŞÜçğıöşü0-9\-]*){0,4})",
    flags=re.IGNORECASE,
)

_ITEM_COLON_QUANTITY_RE = re.compile(
    r"^\s*(?:[-*•]|\d+[.)])?\s*([A-Za-zÇĞİÖŞÜçğıöşü][A-Za-zÇĞİÖŞÜçğıöşü0-9\s\-]{1,45}?)\s*[:–\-]\s*"
    rf"(\d+(?:[.,]\d+)?\s*(?:{_QUANTITY_UNIT_WORDS}|[A-Za-zÇĞİÖŞÜçğıöşü]+))\s*$",
    flags=re.IGNORECASE,
)

_ITEM_STOPWORDS = {
    "iceren",
    "içeren",
    "icersin",
    "içersin",
    "icin",
    "için",
    "siparis",
    "sipariş",
    "malzeme",
    "listesi",
    "liste",
    "pdf",
    "hazirla",
    "hazırla",
    "olustur",
    "oluştur",
    "ver",
    "yap",
    "kaydet",
    "once",
    "önce",
    "bana",
    "sor",
    "ve",
    "ile",
    "olarak",
    "olsun",
    "belge",
    "formu",
    "form",
    "yazisi",
    "yazısı",
}


def is_explicit_blank_template_request(user_request: str) -> bool:
    """Kullanıcının açıkça boş form / boş şablon isteyip istemediğini döndürür."""
    norm = normalize_turkish((user_request or "").lower().replace("’", "'"))
    return any(p in norm for p in _BLANK_TEMPLATE_PHRASES)


def extract_user_supplied_items(text: str) -> list[dict[str, str]]:
    """Kullanıcı isteğinden veya önceki sohbet metninden kalem ve miktar çiftlerini genel kurallarla çıkarır."""
    raw = (text or "").strip()
    if not raw:
        return []

    items: list[dict[str, str]] = []
    seen_keys: set[str] = set()

    def _add_item(name_raw: str, qty_raw: str) -> None:
        clean_qty = " ".join((qty_raw or "").strip().split())
        tokens = [t for t in (name_raw or "").strip(" ,;:.–-|").split() if t]
        while tokens and normalize_turkish(tokens[-1].lower()) in _ITEM_STOPWORDS:
            tokens.pop()
        while tokens and normalize_turkish(tokens[0].lower()) in {"ve", "ile", "bir", "de", "da"}:
            tokens.pop(0)
        if not tokens or not clean_qty:
            return
        clean_name = tr_title_phrase(" ".join(tokens))
        norm_name = normalize_turkish(clean_name.lower())
        if norm_name in {"malzeme 1", "malzeme 2", "main item 1", "main item 2", "kalem", "urun", "ürün"}:
            return
        if any(
            bad in norm_name
            for bad in ("kisilik", "kişilik", "sayfa", "belge", "santiye", "şantiye", "rapor", "resmi", "sade")
        ):
            return
        key = f"{norm_name}::{normalize_turkish(clean_qty.lower())}"
        if key in seen_keys:
            return
        seen_keys.add(key)
        items.append({"item": clean_name, "quantity": clean_qty})

    # 1. Markdown tablo satırları varsa doğrudan oku
    lines = raw.replace("\r\n", "\n").split("\n")
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if "|" in s and idx >= 2 and ("---" in lines[idx - 1] or "|" in lines[idx - 1]):
            if re.fullmatch(r"[\s|:\-]+", s):
                continue
            cells = [c.strip() for c in s.strip("|").split("|") if c.strip()]
            if len(cells) >= 2:
                c0_norm = normalize_turkish(cells[0].lower())
                if c0_norm not in {"kalem", "malzeme", "urun", "item", "ad", "isim", "alan", "bilgi alani"}:
                    _add_item(cells[0], cells[1])
            continue
        m_colon = _ITEM_COLON_QUANTITY_RE.match(s)
        if m_colon:
            _add_item(m_colon.group(1), m_colon.group(2))

    # 2. Cümle içi "<Miktar + Birim> <Kalem Adı>" ifadeleri (ör. "3 çuval pirinç", "8 kutu eldiven", "5 kg kuzu eti")
    clauses = re.split(r"[,;\n]+|\s+ve\s+", raw)
    for cl in clauses:
        for m in _ITEM_QUANTITY_INLINE_RE.finditer(cl):
            qty_part = m.group(1).strip()
            name_part = m.group(2).strip()
            _add_item(name_part, qty_part)

    return items


def extract_user_supplied_body_content(
    user_request: str,
    prior_content: Optional[str] = None,
) -> str:
    """Kullanıcı isteğindeki veya önceki mesajdaki özel paragraf/metin içeriğini komut zarfından ayırarak döndürür."""
    raw = (user_request or "").strip()
    prior = (prior_content or "").strip()

    # 1. İstek içinde iki nokta / yeni satır / tırnak ile verilmiş özel metin bloğu var mı?
    m_block = re.search(
        r"(?:içerik|icerik|metin|paragraf|açıklama|aciklama|not|konu\s+metni|mesaj)\s*[:\-]\s*(.+)",
        raw,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_block:
        cand = m_block.group(1).strip()
        cand = re.sub(
            r"[\s,;.]*\b(?:pdf\s*(?:olarak|ver|yap|kaydet|haz[ıi]rla)|önce\s+bana\s+sor|once\s+bana\s+sor)\b.*$",
            "",
            cand,
            flags=re.IGNORECASE,
        ).strip()
        if len(cand) >= 12:
            return cand

    # 2. Çok satırlı istekte ilk komut satırı dışındaki içerik satırları
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) >= 2:
        body_lines: list[str] = []
        for ln in lines:
            ln_norm = normalize_turkish(ln.lower())
            if re.fullmatch(
                r"(?:bunu\s+)?(?:pdf\s*(?:olarak\s*)?(?:ver|yap|hazirla|kaydet|olustur)|once\s+bana\s+sor|tercihlerimi\s+sor|[\s,;.\-]+)+",
                ln_norm,
            ):
                continue
            body_lines.append(ln)
        if body_lines:
            joined = "\n".join(body_lines).strip()
            if len(joined) >= 15:
                return joined

    # 3. Çok cümleli tek satır istekte "hazırla / PDF ver / önce bana sor" dışındaki bilgi cümleleri
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\s*;\s*", raw) if s.strip()]
    content_sentences: list[str] = []
    for sent in sentences:
        cleaned_s = re.sub(
            r"[\s,;]*\b(?:pdf\s*(?:olarak\s*(?:ver|yap|kaydet|haz[ıi]rla|oluştur)|ver|yap|kaydet|haz[ıi]rla|oluştur)|"
            r"masaüstüne\s+kaydet|masaustune\s+kaydet|"
            r"önce\s+bana\s+sor|once\s+bana\s+sor|tercihlerimi\s+sor|bana\s+sorarak|"
            r"(?:türkçe|turkce|ingilizce|resm[iî]|sade|imzal[ıi]|imzas[ıi]z|tarihsiz|tarih\s+ekleme)(?:\s+olsun)?)\b.*$",
            "",
            sent,
            flags=re.IGNORECASE,
        ).strip(" ,;-")
        if not cleaned_s:
            continue
        s_norm = normalize_turkish(cleaned_s.lower())
        # Yalnızca belge türü başlığı olan çıplak emir cümlesi mi? (ör. "Müşteri bilgilendirme yazısı hazırla")
        stripped_cmd = re.sub(
            r"\b(?:bana|lutfen|bir|adet|yeni|hazirla\w*|olustur\w*|yaz\w*|ver\w*|yap\w*)\b",
            " ",
            s_norm,
        )
        stripped_cmd = " ".join(stripped_cmd.split())
        if stripped_cmd in {
            "musteri bilgilendirme yazisi",
            "bilgilendirme yazisi",
            "duyuru yazisi",
            "teklif yazisi",
            "siparis listesi",
            "malzeme siparis listesi",
            "malzeme listesi",
            "kontrol listesi",
            "onay yazisi",
            "tutanak",
            "dilekce",
            "mektup",
            "belge",
            "yazi",
        }:
            continue
        if len(cleaned_s) >= 15 and len(cleaned_s.split()) >= 3:
            content_sentences.append(cleaned_s)

    if content_sentences:
        return "\n\n".join(content_sentences)

    # 4. Kullanıcı "bunu PDF yap / yukarıdaki metni PDF olarak ver" dediyse önceki sohbet mesajı içeriğini koru
    if prior and len(prior) >= 10:
        return prior

    return ""


def detect_general_pdf_preferences(
    user_request: str,
    *,
    now: Optional[datetime] = None,
    prior_content: Optional[str] = None,
) -> dict[str, Any]:
    """Genel PDF isteğinde verilmiş ve eksik/ilgili tercihleri (dil, üslup, imza, tarih) ve içerik durumunu ayıklar."""
    raw = (user_request or "").strip()
    norm = normalize_turkish(raw.lower().replace("’", "'"))
    layout_prefs = detect_pdf_layout_preferences(raw)
    date_info = resolve_pdf_document_date(raw, document_type="plain", now=now)

    asks_before = any(p in norm for p in _ASK_BEFORE_PHRASES)
    is_blank_template = is_explicit_blank_template_request(raw)
    extracted_items = extract_user_supplied_items(raw)
    if not extracted_items and prior_content:
        extracted_items = extract_user_supplied_items(prior_content)
    extracted_body = extract_user_supplied_body_content(raw, prior_content=prior_content)

    is_simple_list = bool(
        layout_prefs.get("table_only")
        or any(m in norm for m in _SIMPLE_LIST_MARKERS)
        or bool(extracted_items and any(k in norm for k in ("liste", "siparis", "malzeme", "kalem", "tablo")))
    )
    has_explicit_choice_q = bool(
        re.search(
            r"\b(?:turkce\s+mi|ingilizce\s+mi|hangi\s+dilde|resmi\s+mi|sade\s+mi|imzali\s+mi|tarihli\s+mi)\b",
            norm,
        )
    )
    is_open_document_req = (
        (not is_simple_list)
        and (not layout_prefs.get("corporate_explicit"))
        and (not layout_prefs.get("form_explicit"))
        and any(m in norm for m in _AMBIGUOUS_GENERAL_DOC_MARKERS)
    )

    # 1. Dil
    language: Optional[str] = None
    if not re.search(r"\b(?:turkce\s+mi|ingilizce\s+mi|hangi\s+dilde|turkce\s+veya\s+ingilizce|ingilizce\s+veya\s+turkce)\b", norm):
        if re.search(r"\b(?:ingilizce|english|in\s+english)\b", norm):
            language = "en"
        elif re.search(r"\b(?:turkce|turkish)\b", norm):
            language = "tr"
        else:
            for lang_tok, lang_lbl in (
                ("almanca", "Almanca"),
                ("fransizca", "Fransızca"),
                ("arapca", "Arapça"),
                ("rusca", "Rusça"),
                ("ispanyolca", "İspanyolca"),
                ("italyanca", "İtalyanca"),
            ):
                if re.search(rf"\b{lang_tok}\b", norm):
                    language = lang_lbl
                    break

    # 2. Üslup
    tone: Optional[str] = None
    if not re.search(r"\b(?:resmi\s+mi|sade\s+mi|resmi\s+veya\s+sade|sade\s+veya\s+resmi)\b", norm):
        if re.search(r"\b(?:resmi|kurumsal|formal)\b", norm):
            tone = "formal"
        elif re.search(r"\b(?:sade|yalin|basit|kisa\s+ve\s+net|gunluk|plain|informal)\b", norm):
            tone = "plain"

    # 3. İmza (basit sipariş/malzeme listesi için gereksiz — asla sorulmaz!)
    include_signature: Optional[bool] = None
    if not re.search(r"\b(?:imzali\s+mi|imzasiz\s+mi|imza\s+ekleyeyim\s+mi)\b", norm):
        if re.search(
            r"\b(?:imzasiz|imza\s+ekleme\w*|imza\s+olmasin|imza\s+koyma\w*|imza\s+yok|imza\s+alani\s+olmasin|unsigned|without\s+signature)\b",
            norm,
        ):
            include_signature = False
        elif re.search(
            r"\b(?:imzali|imza\s+ekle\w*|imza\s+alani\s+ekle\w*|imzalanabilir|imza\s+blogu|with\s+signature)\b",
            norm,
        ):
            include_signature = True

    # 4. Tarih
    date_pref: Optional[str] = None
    custom_date: Optional[str] = None
    if not re.search(r"\b(?:tarihli\s+mi|tarihsiz\s+mi|hangi\s+tarih)\b", norm):
        if date_info.get("date_suppressed"):
            date_pref = "none"
        elif date_info.get("document_date_source") == "user_today":
            date_pref = "today"
        elif date_info.get("document_date_source") == "user" and date_info.get("document_date"):
            date_pref = "custom"
            custom_date = str(date_info["document_date"])
        elif re.search(r"\b(?:gun\s+ve\s+ay\s+bos|tarih\s+bos\s+birak)\b", norm) or "...../...../" in raw:
            date_pref = "blank"

    # Hangi alanlar gerçekten ilgili ve henüz cevaplanmamış?
    missing_prefs: list[str] = []
    if language is None and (asks_before or has_explicit_choice_q or is_open_document_req):
        missing_prefs.append("pdf_language")
    if tone is None and (asks_before or has_explicit_choice_q or is_open_document_req):
        missing_prefs.append("pdf_tone")
    if include_signature is None and (not is_simple_list) and (asks_before or has_explicit_choice_q or is_open_document_req):
        missing_prefs.append("pdf_signature")
    if date_pref is None and (asks_before or has_explicit_choice_q or is_open_document_req):
        missing_prefs.append("pdf_date")

    should_ask = bool(missing_prefs) and (asks_before or has_explicit_choice_q or is_open_document_req)
    return {
        "asks_before_generating": asks_before,
        "is_simple_list": is_simple_list,
        "is_blank_template": is_blank_template,
        "extracted_items": extracted_items,
        "extracted_body": extracted_body,
        "language": language,
        "tone": tone,
        "include_signature": include_signature,
        "date_pref": date_pref,
        "custom_date": custom_date,
        "start_date": date_info.get("start_date"),
        "delivery_date": date_info.get("delivery_date"),
        "missing_prefs": missing_prefs,
        "should_ask": should_ask,
    }


def _parse_preference_free_text(
    raw_text: str,
    *,
    current_field: str,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Kullanıcının kartta serbest yazdığı tekli veya çoklu tercih yanıtını çözümler."""
    txt = (raw_text or "").strip()
    norm = normalize_turkish(txt.lower().replace("’", "'"))
    found: dict[str, Any] = {}
    if not norm:
        return found

    # Dil
    if re.search(r"\b(?:ingilizce|english)\b", norm):
        found["language"] = "en"
    elif re.search(r"\b(?:turkce|turkish)\b", norm):
        found["language"] = "tr"
    else:
        for tok, lbl in (
            ("almanca", "Almanca"),
            ("fransizca", "Fransızca"),
            ("arapca", "Arapça"),
            ("rusca", "Rusça"),
            ("ispanyolca", "İspanyolca"),
            ("italyanca", "İtalyanca"),
        ):
            if re.search(rf"\b{tok}\b", norm):
                found["language"] = lbl
                break
        if current_field == "pdf_language_custom" and "language" not in found:
            if len(txt) >= 2 and not re.search(r"[\d{}()\[\]]", txt):
                found["language"] = tr_title_phrase(txt)

    # Üslup
    if re.search(r"\b(?:resmi|kurumsal|formal)\b", norm):
        found["tone"] = "formal"
    elif re.search(r"\b(?:sade|yalin|basit|plain|informal)\b", norm):
        found["tone"] = "plain"

    # İmza
    if re.search(
        r"\b(?:imzasiz|imza\s+ekleme\w*|imza\s+olmasin|imza\s+koyma\w*|imza\s+yok|ekleme|hayir|olmasin|unsigned|no\s+signature)\b",
        norm,
    ):
        if current_field == "pdf_signature" or "imza" in norm or "unsigned" in norm or "signature" in norm:
            found["include_signature"] = False
    if "include_signature" not in found and re.search(
        r"\b(?:imzali|imza\s+ekle\w*|imza\s+olsun|ekle|evet|olsun|with\s+signature)\b",
        norm,
    ):
        if current_field == "pdf_signature" or "imza" in norm or "signature" in norm:
            found["include_signature"] = True

    # Tarih
    valid_direct_date = sanitize_and_validate_date_value(txt)
    if valid_direct_date:
        if re.fullmatch(r"\.{2,8}/\.{2,8}/\d{4}", valid_direct_date):
            found["date_pref"] = "blank"
        else:
            found["date_pref"] = "custom"
            found["custom_date"] = valid_direct_date
    else:
        # Serbest cümle içindeki geçerli tarih kalıbını yakala
        date_in_text = resolve_pdf_document_date(txt, document_type="plain", now=now)
        if date_in_text.get("date_suppressed") or (
            current_field == "pdf_date" and re.search(r"\b(?:tarihsiz|ekleme|olmasin|yok|hayir)\b", norm)
        ):
            found["date_pref"] = "none"
        elif date_in_text.get("document_date_source") == "user_today" or (
            current_field == "pdf_date" and re.search(r"\b(?:bugun|bugunun|today)\b", norm)
        ):
            found["date_pref"] = "today"
        elif re.search(r"\b(?:gun\s+ve\s+ay\s+bos|gun\s+ay\s+bos|bos\s+birak|bos\s+sablon)\b", norm):
            found["date_pref"] = "blank"
        elif date_in_text.get("document_date_source") == "user" and date_in_text.get("document_date"):
            found["date_pref"] = "custom"
            found["custom_date"] = str(date_in_text["document_date"])

    return found


def _extract_pdf_full_text(pdf_path: str | Path) -> tuple[bool, int, str]:
    """Oluşturulan PDF dosyasını açıp tüm sayfaların metnini okur."""
    fp = Path(pdf_path)
    if not fp.exists() or not fp.is_file() or fp.stat().st_size == 0:
        return False, 0, ""
    try:
        import pymupdf

        with pymupdf.open(str(fp)) as doc:
            pages = len(doc)
            if pages <= 0:
                return False, 0, ""
            txt = "\n".join(page.get_text("text") or "" for page in doc)
        return True, pages, txt
    except Exception:
        return False, 0, ""


def verify_pdf_against_draft(
    pdf_path: str | Path,
    draft: dict[str, Any],
    *,
    is_general_pdf: bool = False,
) -> dict[str, Any]:
    """İndirilebilir PDF dosyasını açarak taslaktaki doğrulanmış kullanıcı talepleriyle karşılaştırır.

    'PDF oluşturuldu' (file_created) ile 'kullanıcının istediği belge doğru hazırlandı' (content_verified)
    kontrollerini birbirinden ayırır. Kullanıcının bilerek boş bıraktığı alanları hata saymaz; ancak
    açıkça istenen bir alan kaybolmuşsa content_verified=False döner.
    """
    ok_open, page_count, raw_text = _extract_pdf_full_text(pdf_path)
    if not ok_open or not raw_text.strip():
        return {
            "file_created": bool(ok_open),
            "content_verified": False,
            "page_count": page_count,
            "checks": [
                {
                    "field": "pdf_file",
                    "status": "failed",
                    "detail": "PDF dosyası açılamadı veya metin içeriği boş.",
                }
            ],
            "missing_fields": ["PDF dosyası doğrulanabilir metin içermiyor."],
        }

    norm_pdf = normalize_turkish(" ".join(raw_text.lower().split()))
    fields = dict(draft.get("fields") or {})
    provenance = dict(draft.get("provenance") or {})
    checks: list[dict[str, str]] = []
    missing_fields: list[str] = []

    def _is_skipped(field_id: str) -> bool:
        p = provenance.get(field_id)
        return isinstance(p, dict) and str(p.get("source") or "") == "user_skipped"

    def _pass(field: str, detail: str) -> None:
        checks.append({"field": field, "status": "passed", "detail": detail})

    def _blank(field: str, detail: str) -> None:
        checks.append({"field": field, "status": "intentionally_blank", "detail": detail})

    def _fail(field: str, detail: str) -> None:
        checks.append({"field": field, "status": "failed", "detail": detail})
        missing_fields.append(detail)

    # 1. Yer tutucu / uydurma metin kontrolü (boş şablon özellikle istenmediyse)
    is_blank_template = bool(fields.get("is_blank_template"))
    if not is_blank_template:
        for forbidden_tok in ("malzeme 1", "belirtilecek"):
            if forbidden_tok in norm_pdf:
                _fail("placeholder", f"Belgede sabit yer tutucu ifade tespit edildi ({forbidden_tok}).")

    if not is_general_pdf:
        # 2. Görevlendirilen kişi
        person = str(fields.get("assigned_person") or "").strip()
        if person and person != "İlgili Personel":
            p_norm = normalize_turkish(person.lower())
            if p_norm in norm_pdf:
                _pass("assigned_person", f"Görevlendirilen kişi PDF içeriğinde doğrulandı ({person}).")
            else:
                _fail("assigned_person", f"Görevlendirilen kişi ({person}) PDF içeriğinde bulunamadı.")

        # 3. Proje / Şantiye adı
        project = str(fields.get("project_or_site") or "").strip()
        if project:
            proj_norm = normalize_turkish(project.lower())
            if proj_norm in norm_pdf:
                _pass("project_or_site", f"Proje/şantiye adı PDF içeriğinde doğrulandı ({project}).")
            else:
                _fail("project_or_site", f"Proje/şantiye adı ({project}) PDF içeriğinde bulunamadı.")
            req_norm = normalize_turkish(str(draft.get("user_request") or "").lower())
            if "tarihinden itibaren" in norm_pdf and "tarihinden itibaren" not in req_norm:
                _fail("project_or_site_clean", "Proje adına arşivden çevre metin ('tarihinden itibaren') karıştı.")

        # 4. Düzenleyen firma (bilerek boş bırakıldıysa hata sayma)
        company = str(fields.get("issuing_company") or "").strip()
        if company:
            if normalize_turkish(company.lower()) in norm_pdf:
                _pass("issuing_company", "Düzenleyen firma unvanı PDF içeriğinde doğrulandı.")
            else:
                _fail("issuing_company", "Düzenleyen firma unvanı PDF içeriğinde bulunamadı.")
        elif _is_skipped("issuing_company"):
            _blank("issuing_company", "Düzenleyen firma kullanıcı tercihiyle boş bırakıldı.")

        # 5. İmza yetkilisi (bilerek boş bırakıldıysa hata sayma)
        sig_name = str(fields.get("signatory_name") or "").strip()
        if sig_name:
            if normalize_turkish(sig_name.lower()) in norm_pdf:
                _pass("signatory_name", "İmza yetkilisi PDF içeriğinde doğrulandı.")
            else:
                _fail("signatory_name", "İmza yetkilisi PDF içeriğinde bulunamadı.")
        elif _is_skipped("signatory_name"):
            _blank("signatory_name", "İmza yetkilisi kullanıcı tercihiyle boş bırakıldı.")

        # 6. T.C. Kimlik No kontrolü (istendi / bastırıldı / bilerek boş bırakıldı)
        require_tc = bool(draft.get("require_tc_kimlik"))
        tc_suppressed = bool(fields.get("tc_suppressed"))
        tc_val = str(fields.get("tc_kimlik_no") or "").strip()
        if tc_suppressed:
            has_tc_label = bool(re.search(r"\bt\.?\s*c\.?\s*kimlik\b|\btckn\b", norm_pdf))
            has_11_digits = bool(re.search(r"(?<!\d)\d{11}(?!\d)", raw_text))
            if has_tc_label or has_11_digits:
                _fail("tc_kimlik_no", "Kullanıcı T.C. eklenmemesini istediği hâlde PDF'de kimlik bilgisi bulundu.")
            else:
                _pass("tc_kimlik_no", "Kullanıcı tercihi gereği T.C. alanı PDF'ye eklenmedi.")
        elif require_tc:
            if tc_val:
                if tc_val in raw_text:
                    _pass("tc_kimlik_no", "Doğrulanmış T.C. Kimlik No PDF içeriğinde doğrulandı.")
                else:
                    _fail("tc_kimlik_no", "Kullanıcının istediği ve onayladığı T.C. Kimlik No PDF içeriğinde bulunamadı.")
            elif _is_skipped("tc_kimlik_no"):
                if "kimlik no" in norm_pdf or "t.c." in norm_pdf:
                    _blank("tc_kimlik_no", "T.C. Kimlik No kullanıcı tercihiyle PDF'de boş bırakıldı.")
                else:
                    _fail("tc_kimlik_no", "Boş bırakılan T.C. alanı PDF'de yer almadı.")
            else:
                _fail("tc_kimlik_no", "Kullanıcı T.C. Kimlik No istediği hâlde PDF'de doğrulanmış kimlik bilgisi yok.")

        # 7. Belge tarihi tercihi
        date_suppressed = bool(fields.get("date_suppressed"))
        doc_date = str(fields.get("document_date") or "").strip()
        is_revised_plain = bool(str(fields.get("revised_draft_markdown") or "").strip())
        if date_suppressed:
            if re.search(r"(?im)^\s*tarih\s*:", raw_text):
                _fail("document_date", "Tarihsiz belge istendiği hâlde PDF'de 'Tarih:' satırı basıldı.")
            else:
                _pass("document_date", "Kullanıcı tercihi gereği belge tarihi satırı basılmadı.")
        elif doc_date and not is_revised_plain:
            if doc_date in raw_text:
                _pass("document_date", f"Belge tarihi PDF içeriğinde doğrulandı ({doc_date}).")
            else:
                _fail("document_date", f"Belge tarihi ({doc_date}) PDF içeriğinde bulunamadı.")

        # 8. Özel görev cümlesi
        custom_duty = str(fields.get("custom_duty_clause") or "").strip()
        if custom_duty:
            duty_tokens = [
                t for t in normalize_turkish(custom_duty.lower()).split()
                if len(t) >= 4
            ]
            matched_duty = sum(1 for t in duty_tokens if t in norm_pdf)
            if not duty_tokens or matched_duty >= max(1, int(len(duty_tokens) * 0.6)):
                _pass("custom_duty_clause", "Özel görev cümlesi PDF içeriğinde doğrulandı.")
            else:
                _fail("custom_duty_clause", "Kullanıcının verdiği özel görev cümlesi PDF içeriğinde bulunamadı.")

        # 9. Ayrıntı düzeyi kontrolü
        if str(fields.get("detail_level") or "") == "detailed":
            if len(raw_text.strip()) >= 320:
                _pass("detail_level", "Ayrıntılı anlatım kapsamı PDF içeriğinde doğrulandı.")
            else:
                _fail("detail_level", "Kullanıcı ayrıntılı yazı istediği hâlde PDF metni aşırı kısa kaldı.")

        # 10. İmzalanmış/tamamlanmış uydurma ifade kontrolü
        if "imzalanmistir" in norm_pdf:
            _fail("honesty", "Taslak yazıda gerçekleşmemiş 'imzalanmıştır' beyanı tespit edildi.")
    else:
        # Genel PDF kontrolleri: sipariş kalemleri, tarih tercihi, arşiv kaynak sayfaları
        user_items = list(fields.get("user_items") or [])
        for it in user_items:
            item_name = str(it.get("item") or "").strip()
            qty_val = str(it.get("quantity") or "").strip()
            if item_name and normalize_turkish(item_name.lower()) not in norm_pdf:
                _fail("user_items", f"İstenen kalem ({item_name}) PDF içeriğinde bulunamadı.")
            if qty_val and normalize_turkish(qty_val.lower()) not in norm_pdf:
                _fail("user_items", f"İstenen miktar ({qty_val}) PDF içeriğinde bulunamadı.")
        if user_items and not any(c["field"] == "user_items" and c["status"] == "failed" for c in checks):
            _pass("user_items", f"{len(user_items)} sipariş kalemi ve miktarı PDF içeriğinde doğrulandı.")

        date_pref = str(fields.get("date_pref") or "none").strip()
        if date_pref == "none":
            if re.search(r"(?im)^\s*(?:tarih|date)\s*:", raw_text):
                _fail("date_pref", "Tarihsiz tercihine rağmen PDF'de tarih satırı basıldı.")
            else:
                _pass("date_pref", "Tarihsiz belge tercihi PDF içeriğinde doğrulandı.")

    return {
        "file_created": True,
        "content_verified": len(missing_fields) == 0,
        "page_count": page_count,
        "checks": checks,
        "missing_fields": missing_fields,
    }


def render_official_letter_markdown(
    fields: dict[str, Any],
    *,
    require_tc_kimlik: bool = False,
) -> str:
    """Yapısal alanlardan temiz, resmî dilde, tablosuz yazışma Markdown metni üretir.

    'detail_level == detailed' olduğunda aynı karar cümlesini tekrarlamadan, dayanağı olmayan
    hukuki yetki/unvan veya 'imzalanmıştır' beyanı uydurmadan çok paragraflı ayrıntılı metin üretir.
    """
    company = str(fields.get("issuing_company") or "").strip()
    if is_forbidden_issuing_company(company):
        company = ""
    person = str(fields.get("assigned_person") or "").strip() or "........................"
    project = str(fields.get("project_or_site") or "").strip()
    role = str(fields.get("role_title") or "şantiye şefi").strip()
    detail_level = str(fields.get("detail_level") or "normal").strip().lower()
    date_suppressed = bool(fields.get("date_suppressed"))
    raw_doc_date = fields.get("document_date")
    if date_suppressed:
        doc_date = ""
    else:
        doc_date = str(raw_doc_date).strip() if raw_doc_date else ""
    start_date = str(fields.get("start_date") or "").strip()
    delivery_date = str(fields.get("delivery_date") or "").strip()
    subject = str(fields.get("subject") or f"{tr_title_phrase(role)} Ataması").strip()
    tc_val = str(fields.get("tc_kimlik_no") or "").strip()
    tc_suppressed = bool(fields.get("tc_suppressed"))
    custom_duty_clause = str(fields.get("custom_duty_clause") or "").strip()
    sig_name = str(fields.get("signatory_name") or "").strip()
    sig_title = str(fields.get("signatory_title") or "").strip()
    if is_forbidden_issuing_company(sig_name):
        sig_name = ""

    company_phrase = company if company else "[Düzenleyen Firma Unvanı: ........................................]"
    if project:
        location_clause = f"{turkish_locative_suffix(project)} "
        project_ref = project
    else:
        location_clause = ""
        project_ref = "ilgili proje sahası"

    effective_require_tc = bool(require_tc_kimlik and not tc_suppressed)
    body_paragraphs: list[str] = []

    if detail_level == "detailed":
        # Paragraf 1: Görevlendirme kararı ve kimlik/tarih çerçevesi
        p1_parts = [
            f"{company_phrase} bünyesinde yürütülen {project_ref} kapsamındaki saha çalışmalarının sevk ve idaresi amacıyla {person}, {location_clause}{role} olarak görevlendirilmiştir."
        ]
        if start_date:
            p1_parts.append(f"Söz konusu görevlendirme {start_date} tarihi itibarıyla geçerlidir.")
        body_paragraphs.append(" ".join(p1_parts))

        if effective_require_tc:
            if tc_val:
                body_paragraphs.append(f"Görevlendirilen Personel T.C. Kimlik No: {tc_val}")
            else:
                body_paragraphs.append("T.C. Kimlik No: ........................")

        # Paragraf 2: Görev kapsamı ve saha koordinasyonu (dayanaksız kanun maddesi/ek yetki uydurmadan)
        p2_parts: list[str] = []
        if custom_duty_clause:
            p2_parts.append(custom_duty_clause)
        p2_parts.append(
            f"Görev süresi boyunca {person}; {project_ref} sahasında yürütülen imalatların onaylı proje ve iş programına uygun biçimde ilerlemesini takip edecek, günlük saha koordinasyonunu sağlayacak, alt yüklenici ve tedarik ekipleri arasındaki uygulama akışını düzenleyecek ve saha ilerleme durumunu düzenli aralıklarla şirket yönetimine raporlayacaktır."
        )
        body_paragraphs.append(" ".join(p2_parts))

        # Paragraf 3: Saha iletişimi, kayıt düzeni ve teslim/bildirim çerçevesi
        p3_parts: list[str] = [
            f"Şantiye bünyesindeki teknik yazışmalar, malzeme ve ekipman talepleri ile saha kayıtlarının düzenli tutulması süreçlerinde proje paydaşlarıyla koordinasyon {role} üzerinden yürütülecektir."
        ]
        if delivery_date:
            p3_parts.append(f"Çalışmalara ilişkin öngörülen teslim tarihi {delivery_date} olarak kayda alınmıştır.")
        body_paragraphs.append(" ".join(p3_parts))

        # Paragraf 4: Resmî kapanış (imzalanmıştır / iki nüsha gibi gerçekleşmemiş beyan içermez)
        body_paragraphs.append(
            "İşbu görevlendirme yazısı, ilgili idare, proje paydaşları ve taraflara sunulmak üzere düzenlenmiştir."
        )
    else:
        body_paragraphs.append(
            f"{company_phrase} tarafından {person}, {location_clause}{role} olarak görevlendirilmiştir."
        )

        if custom_duty_clause:
            body_paragraphs.append(custom_duty_clause)

        if effective_require_tc:
            if tc_val:
                body_paragraphs.append(f"Görevlendirilen Personel T.C. Kimlik No: {tc_val}")
            else:
                body_paragraphs.append("T.C. Kimlik No: ........................")

        if start_date:
            body_paragraphs.append(f"Göreve başlama tarihi {start_date} olarak belirlenmiştir.")
        if delivery_date:
            body_paragraphs.append(f"Teslim tarihi {delivery_date} olarak belirlenmiştir.")

        body_paragraphs.append(
            "İşbu görevlendirme yazısı ilgili makamlara ve taraflara sunulmak üzere düzenlenmiştir."
        )

    sig_block: list[str] = []
    if company:
        sig_block.append(company)
    if sig_name:
        sig_block.append(sig_name)
    if sig_title:
        sig_block.append(sig_title)
    if not sig_name and not sig_title:
        sig_block.append("Yetkili İmza")
        sig_block.append("Adı Soyadı / Unvanı: ........................")
    else:
        sig_block.append("İmza: ........................")

    parts: list[str] = []
    if doc_date:
        parts.append(f"Tarih: {doc_date}")
    parts.extend(
        [
            f"Konu: {subject}",
            "",
            "\n\n".join(body_paragraphs),
            "",
            "\n".join(sig_block),
        ]
    )
    return "\n".join(parts)


class OfficialDocumentService:
    """Resmî belge ve genel PDF hazırlama akışları ile etkileşimli soru kartları için kalıcı durum makinesi."""

    def __init__(
        self,
        catalog: CatalogModel,
        pdf_export: PdfExportService,
        general_pdf_builder: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        provider: Any = None,
        ollama: Any = None,
        chat_title_service: Any = None,
    ) -> None:
        self.catalog = catalog
        self.pdf_export = pdf_export
        self._general_pdf_builder = general_pdf_builder
        self._provider = provider
        self._ollama = ollama
        self._chat_title_service = chat_title_service
        self._bulk_research_handler: Optional[Callable[..., dict[str, Any]]] = None
        self._person_field_table_handler: Optional[Callable[..., dict[str, Any]]] = None
        self._entity_disambiguation_handler: Optional[Callable[..., dict[str, Any]]] = None
        self._doc_locks_guard = threading.Lock()
        self._doc_locks: dict[str, threading.RLock] = {}

    def set_llm_provider(self, provider: Any, ollama: Any = None) -> None:
        self._provider = provider
        self._ollama = ollama

    def set_chat_title_service(self, chat_title_service: Any) -> None:
        self._chat_title_service = chat_title_service

    def set_bulk_research_handler(self, handler: Optional[Callable[..., dict[str, Any]]]) -> None:
        self._bulk_research_handler = handler

    def set_person_field_table_handler(self, handler: Optional[Callable[..., dict[str, Any]]]) -> None:
        self._person_field_table_handler = handler

    def set_entity_disambiguation_handler(self, handler: Optional[Callable[..., dict[str, Any]]]) -> None:
        self._entity_disambiguation_handler = handler

    def set_general_pdf_builder(
        self,
        builder: Optional[Callable[[dict[str, Any]], dict[str, Any]]],
    ) -> None:
        self._general_pdf_builder = builder

    def _get_doc_lock(self, document_id: str) -> threading.RLock:
        with self._doc_locks_guard:
            lock = self._doc_locks.get(document_id)
            if lock is None:
                lock = threading.RLock()
                self._doc_locks[document_id] = lock
            return lock

    @staticmethod
    def is_official_letter_workflow_request(question: str) -> bool:
        """İsteğin resmî yazışma (atama/görevlendirme yazısı) iş akışına girip girmeyeceğini belirler."""
        prefs = detect_pdf_layout_preferences(question)
        return prefs.get("document_type") == "official_letter"

    @staticmethod
    def is_general_pdf_preference_workflow_request(
        question: str,
        *,
        export_pdf: bool = False,
        save_to_desktop: bool = False,
    ) -> bool:
        """Genel PDF isteğinin şablonsuz ortak PDF akışına (gerekirse tercih kartlarıyla) girip girmeyeceğini belirler."""
        if OfficialDocumentService.is_official_letter_workflow_request(question):
            return False
        norm = normalize_turkish((question or "").lower())
        wants_pdf = bool(export_pdf or save_to_desktop or "pdf" in norm)
        if not wants_pdf:
            return False
        gprefs = detect_general_pdf_preferences(question)
        if gprefs.get("should_ask"):
            return True
        # Açık Python/Excel/özel tablo şablonu isteniyorsa ajan aracına bırak
        if any(
            kw in norm
            for kw in (
                "python",
                "betik",
                "kod",
                "matplotlib",
                "grafik",
                "excel",
                "xlsx",
                "csv",
                "sadece tablo",
                "yalnizca tablo",
                "kurumsal rapor",
                "formu hazirla",
                "form duzeni",
            )
        ):
            return False
        # Açık sipariş/malzeme kalemleri içeren liste PDF isteği -> doğrudan ortak PDF servisi
        if gprefs.get("is_simple_list") and gprefs.get("extracted_items"):
            return True
        # Arşiv belgelerini karşılaştırma / kaynak sayfalı özet PDF isteği -> doğrudan ortak PDF servisi
        if re.search(
            r"\b(?:karsilastir\w*|teslim\s+sure\w*|kaynak\s+sayfa\w*|farkin\s+ise\s+etkisi)\b",
            norm,
        ):
            return True
        return False

    # ------------------------------------------------------------------
    # Arşiv ve Kurum Profili Doğrulaması
    # ------------------------------------------------------------------

    def _search_archive_person_records(
        self,
        person_name: Optional[str],
        project_or_site: Optional[str] = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Optional[str]]:
        """Aktif arşiv sürümlerinden kişiye dair doğrulanabilir kayıtları ve canonical proje yazımını toplar."""
        if not person_name:
            return [], [], None

        person_norm = normalize_turkish(person_name.lower())
        tokens = [t for t in person_norm.split() if len(t) >= 2]
        if not tokens:
            return [], [], None

        conn = self.catalog._conn
        docs = conn.execute(
            """
            SELECT d.id AS doc_id, d.file_name, d.file_path, d.category,
                   d.modified_at AS doc_modified_at,
                   dv.id AS version_id, dv.version_number, dv.sha256,
                   dv.modified_at AS version_modified_at
            FROM documents d
            JOIN document_versions dv ON dv.doc_id = d.id AND dv.is_active = 1
            WHERE d.is_deleted = 0
            ORDER BY d.id ASC
            """
        ).fetchall()

        raw_records: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        seen_cite_keys: set[tuple[int, Optional[int]]] = set()
        canonical_project: Optional[str] = None
        proj_tokens = [
            t
            for t in normalize_turkish((project_or_site or "").lower()).split()
            if len(t) >= 2 and t not in {"santiyesi", "santiye", "projesi", "proje"}
        ]

        for d in docs:
            did = int(d["doc_id"])
            vid = int(d["version_id"])
            ver_num = int(d["version_number"] or 1)
            mod_at = str(d["version_modified_at"] or d["doc_modified_at"] or "").strip()
            fname = str(d["file_name"] or "")
            fpath = str(d["file_path"] or "")
            fname_norm = normalize_turkish(fname.lower())
            is_appt_by_name = any(m in fname_norm for m in _APPOINTMENT_LETTER_MARKERS)
            is_pers_by_name = any(m in fname_norm for m in _PERSONNEL_RECORD_MARKERS)
            matched_structured_cells = False

            # 1. Yapısal tablo hücreleri (Excel/CSV bordro/personel listesi — her satır kesin sınır!)
            cell_rows = conn.execute(
                """
                SELECT sheet_name, row_index, col_index, column_header, raw_value
                FROM cells
                WHERE doc_id = ? AND version_id = ?
                ORDER BY sheet_name, row_index, col_index
                """,
                (did, vid),
            ).fetchall()
            if cell_rows:
                by_sheet_row: dict[tuple[str, int], dict[str, str]] = {}
                for cr in cell_rows:
                    sh = str(cr["sheet_name"] or "Sayfa1")
                    ridx = int(cr["row_index"])
                    hdr = str(cr["column_header"] or f"col_{cr['col_index']}")
                    val = str(cr["raw_value"] or "").strip()
                    if val:
                        by_sheet_row.setdefault((sh, ridx), {})[hdr] = val
                for (sh, ridx), row_map in by_sheet_row.items():
                    row_text = " | ".join(f"{k}: {v}" for k, v in row_map.items())
                    row_norm = normalize_turkish(row_text.lower())
                    if all(t in row_norm for t in tokens):
                        matched_structured_cells = True
                        tc_val: Optional[str] = None
                        comp_val: Optional[str] = None
                        proj_val: Optional[str] = None
                        role_val: Optional[str] = None
                        for hk, hv in row_map.items():
                            hkn = normalize_turkish(hk.lower())
                            if any(k in hkn for k in ("tc", "kimlik")):
                                ok, ctc, _ = validate_tc_kimlik_no(hv)
                                if ok:
                                    tc_val = ctc
                            elif any(k in hkn for k in ("firma", "sirket", "isveren", "kurum")):
                                if not is_forbidden_issuing_company(hv):
                                    comp_val = hv
                            elif any(k in hkn for k in ("proje", "santiye", "lokasyon", "yer")):
                                proj_val = hv
                            elif any(k in hkn for k in ("gorev", "unvan", "pozisyon")):
                                role_val = hv
                        if not tc_val:
                            tc_val = _extract_valid_tc_near_person(row_text, person_name)
                        if not comp_val:
                            comp_val = _extract_company_from_text(row_text, project_or_site=project_or_site)
                        if not proj_val:
                            proj_val = _extract_project_from_text(row_text)
                        raw_records.append(
                            {
                                "person_name": person_name,
                                "tc_kimlik_no": tc_val,
                                "company_name": comp_val,
                                "project_or_site": proj_val,
                                "role": role_val,
                                "is_appointment_letter": is_appt_by_name,
                                "is_personnel_record": True,
                                "doc_id": did,
                                "version_id": vid,
                                "version_number": ver_num,
                                "modified_at": mod_at,
                                "file_name": fname,
                                "file_path": fpath,
                                "sheet_name": sh,
                                "row_index": ridx,
                                "page_number": None,
                            }
                        )
                        if (did, vid) not in seen_cite_keys:
                            seen_cite_keys.add((did, vid))
                            citations.append(
                                {
                                    "doc_id": did,
                                    "version_id": vid,
                                    "file_name": fname,
                                    "file_path": fpath,
                                    "sheet_name": sh,
                                    "section_title": f"{sh} · Satır {ridx}",
                                    "source_type": "archive",
                                }
                            )

            # 2. Metin parçaları (chunks — sayfa numarası her chunk için birebir korunur!)
            chunk_rows = conn.execute(
                """
                SELECT id, page_number, chunk_index, text
                FROM chunks
                WHERE doc_id = ? AND version_id = ?
                ORDER BY chunk_index ASC
                """,
                (did, vid),
            ).fetchall()
            if not chunk_rows:
                continue
            full_doc_text = "\n".join(str(c["text"] or "") for c in chunk_rows)
            full_norm = normalize_turkish(full_doc_text.lower())

            # Canonical proje adı yazımı (ör. 'rams ayazaga santiyesi' -> 'RAMS Ayazağa Şantiyesi';
            # yalnızca proje kelimelerini hizalar, '2026 tarihinden itibaren' gibi çevre metni ASLA katmaz)
            if proj_tokens and not canonical_project and all(t in full_norm for t in proj_tokens):
                cand_p = _find_canonical_project_spelling(full_doc_text, project_or_site)
                if cand_p:
                    canonical_project = cand_p


            # Yapısal Excel/CSV satırları zaten eşleştiyse serbest özet metninden ikinci kez kayıt üretme
            if matched_structured_cells:
                continue

            if not all(t in full_norm for t in tokens):
                continue

            is_appt_doc = is_appt_by_name or any(m in full_norm[:320] for m in _APPOINTMENT_LETTER_MARKERS)
            is_pers_doc = (not is_appt_doc) and (
                is_pers_by_name or any(m in full_norm for m in _PERSONNEL_RECORD_MARKERS)
            )
            doc_company_fallback = _extract_company_from_text(full_doc_text[:1000], project_or_site=project_or_site)
            doc_project_fallback = _extract_project_from_text(full_doc_text[:1000])

            matched_any_chunk_page: Optional[int] = None
            for ch in chunk_rows:
                ch_text = str(ch["text"] or "")
                ch_norm = normalize_turkish(ch_text.lower())
                if not all(t in ch_norm for t in tokens):
                    continue
                ch_page = ch["page_number"]
                if matched_any_chunk_page is None:
                    matched_any_chunk_page = ch_page

                ch_lines = ch_text.splitlines()
                matched_line_indices = [
                    idx for idx, ln in enumerate(ch_lines) if all(t in normalize_turkish(ln.lower()) for t in tokens)
                ]
                if not matched_line_indices:
                    matched_blocks = [ch_text[:1800]]
                else:
                    matched_blocks = [
                        "\n".join(ch_lines[max(0, idx - 1) : min(len(ch_lines), idx + 6)])
                        for idx in matched_line_indices
                    ]
                for blk in matched_blocks:
                    tc_val = _extract_valid_tc_near_person(blk, person_name)
                    comp_val = _extract_company_from_text(blk, project_or_site=project_or_site) or doc_company_fallback
                    proj_val = _extract_project_from_text(blk) or doc_project_fallback
                    raw_records.append(
                        {
                            "person_name": person_name,
                            "tc_kimlik_no": tc_val,
                            "company_name": comp_val,
                            "project_or_site": proj_val,
                            "role": None,
                            "is_appointment_letter": is_appt_doc,
                            "is_personnel_record": is_pers_doc or bool(tc_val),
                            "doc_id": did,
                            "version_id": vid,
                            "version_number": ver_num,
                            "modified_at": mod_at,
                            "file_name": fname,
                            "file_path": fpath,
                            "page_number": ch_page,
                            "sheet_name": None,
                            "row_index": None,
                        }
                    )

            if (did, vid) not in seen_cite_keys:
                seen_cite_keys.add((did, vid))
                citations.append(
                    {
                        "doc_id": did,
                        "version_id": vid,
                        "file_name": fname,
                        "file_path": fpath,
                        "page_number": matched_any_chunk_page if matched_any_chunk_page is not None else chunk_rows[0]["page_number"],
                        "section_title": "Arşiv belgesi",
                        "source_type": "archive",
                    }
                )

        # Kayıtları benzersiz kişi kümelerine (identity cluster) ayır
        clusters: list[dict[str, Any]] = []
        for rec in raw_records:
            tc = rec.get("tc_kimlik_no")
            comp_n = normalize_turkish(str(rec.get("company_name") or "").lower())
            proj_n = normalize_turkish(str(rec.get("project_or_site") or "").lower())

            matched_cluster: Optional[dict[str, Any]] = None
            for cl in clusters:
                if tc and cl.get("tc_kimlik_no"):
                    if tc == cl["tc_kimlik_no"]:
                        matched_cluster = cl
                        break
                    continue
                if not tc and not cl.get("tc_kimlik_no"):
                    if comp_n and cl.get("company_norm") and comp_n == cl["company_norm"] and (
                        not proj_n or not cl.get("project_norm") or proj_n == cl["project_norm"]
                    ):
                        matched_cluster = cl
                        break
                    if not comp_n and not cl.get("company_norm") and proj_n and proj_n == cl.get("project_norm"):
                        matched_cluster = cl
                        break
                elif (comp_n and comp_n == cl.get("company_norm")) and (
                    proj_n and proj_n == cl.get("project_norm")
                ):
                    matched_cluster = cl
                    break

            if matched_cluster is None:
                clusters.append(
                    {
                        "cluster_id": f"person_{len(clusters) + 1}",
                        "person_name": rec["person_name"],
                        "tc_kimlik_no": tc,
                        "company_name": rec.get("company_name"),
                        "company_norm": comp_n,
                        "project_or_site": rec.get("project_or_site"),
                        "project_norm": proj_n,
                        "role": rec.get("role"),
                        "has_corroborating_record": bool(rec.get("is_personnel_record") and not rec.get("is_appointment_letter")),
                        "only_appointment_letter": bool(rec.get("is_appointment_letter")),
                        "doc_id": rec["doc_id"],
                        "version_id": rec["version_id"],
                        "version_number": rec.get("version_number", 1),
                        "modified_at": rec.get("modified_at") or "",
                        "file_name": rec["file_name"],
                        "page_number": rec.get("page_number"),
                        "sheet_name": rec.get("sheet_name"),
                        "row_index": rec.get("row_index"),
                        "records": [rec],
                    }
                )
            else:
                matched_cluster["records"].append(rec)
                if not matched_cluster.get("tc_kimlik_no") and tc and not rec.get("is_appointment_letter"):
                    matched_cluster["tc_kimlik_no"] = tc
                if not matched_cluster.get("company_name") and rec.get("company_name"):
                    matched_cluster["company_name"] = rec["company_name"]
                    matched_cluster["company_norm"] = comp_n
                if not matched_cluster.get("project_or_site") and rec.get("project_or_site"):
                    matched_cluster["project_or_site"] = rec["project_or_site"]
                    matched_cluster["project_norm"] = proj_n
                if rec.get("is_personnel_record") and not rec.get("is_appointment_letter"):
                    matched_cluster["has_corroborating_record"] = True
                    matched_cluster["only_appointment_letter"] = False
                    matched_cluster["doc_id"] = rec["doc_id"]
                    matched_cluster["version_id"] = rec["version_id"]
                    matched_cluster["version_number"] = rec.get("version_number", 1)
                    matched_cluster["modified_at"] = rec.get("modified_at") or ""
                    matched_cluster["file_name"] = rec["file_name"]
                    matched_cluster["page_number"] = rec.get("page_number")
                    matched_cluster["sheet_name"] = rec.get("sheet_name")
                    matched_cluster["row_index"] = rec.get("row_index")

        return clusters, citations, canonical_project

    @staticmethod
    def _collect_candidate_tc_sources(clusters: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Kümelerdeki tüm doğrulanabilir T.C. kaynaklarını belge/sürüm/sayfa ve maskeli son 4 haneyle listeler."""
        sources: list[dict[str, Any]] = []
        seen_tc_doc: set[tuple[str, int, int]] = set()
        for cl in clusters:
            for rec in cl.get("records") or []:
                tc = str(rec.get("tc_kimlik_no") or "").strip()
                if not tc or rec.get("is_appointment_letter"):
                    continue
                did = int(rec.get("doc_id") or 0)
                vid = int(rec.get("version_id") or 0)
                key = (tc, did, vid)
                if key in seen_tc_doc:
                    continue
                seen_tc_doc.add(key)
                ver_num = int(rec.get("version_number") or 1)
                mod_short = _format_source_date_short(rec.get("modified_at"))
                ver_part = f"v{ver_num}" + (f" · {mod_short}" if mod_short else "")
                if rec.get("page_number") is not None:
                    loc_part = f"Sayfa {rec['page_number']}"
                elif rec.get("sheet_name") and rec.get("row_index") is not None:
                    loc_part = f"{rec['sheet_name']} · Satır {rec['row_index']}"
                else:
                    loc_part = "Sayfa 1"
                masked = mask_tc_kimlik_no(tc)
                fname = str(rec.get("file_name") or f"Belge #{did}")
                label = f"{fname} ({ver_part} · {loc_part} · {masked})"
                sources.append(
                    {
                        "option_id": f"tc_src:{len(sources) + 1}",
                        "label": label,
                        "tc_kimlik_no": tc,
                        "masked_tc": masked,
                        "last4": tc[-4:],
                        "doc_id": did,
                        "version_id": vid,
                        "version_number": ver_num,
                        "modified_at": rec.get("modified_at") or "",
                        "date_short": mod_short,
                        "file_name": fname,
                        "page_number": rec.get("page_number"),
                        "sheet_name": rec.get("sheet_name"),
                        "row_index": rec.get("row_index"),
                        "location_label": loc_part,
                        "company_name": rec.get("company_name") or "",
                        "project_or_site": rec.get("project_or_site") or "",
                    }
                )
        return sources

    def _collect_candidate_firms(
        self,
        org_profiles: list[dict[str, Any]],
        archive_clusters: list[dict[str, Any]],
        project_or_site: Optional[str],
    ) -> list[dict[str, Any]]:
        """Kurum profillerinden ve arşiv kayıtlarından doğrulanmış aday firmaları derler."""
        candidates: list[dict[str, Any]] = []
        seen_norm: dict[str, dict[str, Any]] = {}

        def _firm_key(name: str) -> str:
            return re.sub(r"[^a-z0-9]+", " ", normalize_turkish(name.lower())).strip()

        for p in org_profiles:
            lname = str(p.get("legal_name") or "").strip()
            if not lname or is_forbidden_issuing_company(lname):
                continue
            key = _firm_key(lname)
            item = {
                "option_id": f"profile:{p['id']}",
                "legal_name": lname,
                "address": p.get("address") or "",
                "signatory_name": p.get("signatory_name") or "",
                "signatory_title": p.get("signatory_title") or "",
                "require_tc_kimlik": bool(p.get("require_tc_kimlik")),
                "is_default": bool(p.get("is_default")),
                "profile_id": int(p["id"]),
                "source": "org_profile",
            }
            seen_norm[key] = item
            candidates.append(item)

        proj_norm = _firm_key(project_or_site or "")
        for cl in archive_clusters:
            cname = str(cl.get("company_name") or "").strip()
            if not cname or is_forbidden_issuing_company(cname):
                continue
            key = _firm_key(cname)
            if proj_norm and key == proj_norm:
                continue
            if key in seen_norm:
                seen_norm[key].setdefault("archive_doc_id", cl.get("doc_id"))
                seen_norm[key].setdefault("archive_version_id", cl.get("version_id"))
                seen_norm[key].setdefault("archive_file_name", cl.get("file_name"))
            else:
                item = {
                    "option_id": f"archive_firm:{len(candidates) + 1}",
                    "legal_name": cname,
                    "address": "",
                    "signatory_name": "",
                    "signatory_title": "",
                    "require_tc_kimlik": False,
                    "is_default": False,
                    "profile_id": None,
                    "source": "archive",
                    "doc_id": cl.get("doc_id"),
                    "version_id": cl.get("version_id"),
                    "file_name": cl.get("file_name"),
                }
                seen_norm[key] = item
                candidates.append(item)

        return candidates

    def _build_field_provenance(
        self,
        value: Any,
        source: str,
        *,
        doc_id: Optional[int] = None,
        version_id: Optional[int] = None,
        version_number: Optional[int] = None,
        modified_at: Optional[str] = None,
        file_name: Optional[str] = None,
        page_number: Optional[int] = None,
        sheet_name: Optional[str] = None,
        row_index: Optional[int] = None,
        profile_id: Optional[int] = None,
        is_sensitive: bool = False,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "source": source,
            "value": mask_tc_kimlik_no(str(value)) if (is_sensitive and value) else (value or ""),
        }
        if doc_id is not None:
            entry["doc_id"] = int(doc_id)
        if version_id is not None:
            entry["version_id"] = int(version_id)
        if version_number is not None:
            entry["version_number"] = int(version_number)
        if modified_at:
            entry["modified_at"] = str(modified_at)
        if file_name:
            entry["file_name"] = str(file_name)
        if page_number is not None:
            entry["page_number"] = int(page_number)
        if sheet_name:
            entry["sheet_name"] = str(sheet_name)
        if row_index is not None:
            entry["row_index"] = int(row_index)
        if profile_id is not None:
            entry["profile_id"] = int(profile_id)
        return entry

    # ------------------------------------------------------------------
    # Yeni Resmî Belge veya Genel PDF İsteğini Başlatma
    # ------------------------------------------------------------------

    def start_official_document_workflow(
        self,
        *,
        question: str,
        task_id: str,
        session_id: Optional[str] = None,
        save_to_desktop: bool = False,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Kullanıcının resmî yazı isteğini analiz eder, doğrular ve PDF üretir veya soru kartı açar."""
        extracted = extract_official_document_fields(question, now=now)
        org_profiles = self.catalog.list_organization_profiles()
        clusters, citations, canonical_project = self._search_archive_person_records(
            extracted.get("assigned_person"),
            project_or_site=extracted.get("project_or_site"),
        )
        if canonical_project and extracted.get("project_or_site"):
            extracted["project_or_site"] = canonical_project

        fields: dict[str, Any] = {
            "assigned_person": extracted.get("assigned_person") or "",
            "project_or_site": extracted.get("project_or_site") or "",
            "role_title": extracted.get("role_title") or "şantiye şefi",
            "issuing_company": extracted.get("issuing_company") or "",
            "signatory_name": extracted.get("signatory_name") or "",
            "signatory_title": extracted.get("signatory_title") or "",
            "document_date": extracted["document_date"] or "",
            "date_suppressed": bool(extracted.get("date_suppressed")),
            "start_date": extracted.get("start_date") or "",
            "delivery_date": extracted.get("delivery_date") or "",
            "tc_kimlik_no": extracted.get("tc_kimlik_no") or "",
            "tc_suppressed": bool(extracted.get("tc_suppressed")),
            "visible_title": extracted["visible_title"],
            "subject": extracted["subject"],
            "custom_duty_clause": extracted.get("custom_duty_clause") or "",
            "detail_level": extracted.get("detail_level") or "normal",
        }

        provenance: dict[str, Any] = {}
        if fields["assigned_person"]:
            provenance["assigned_person"] = self._build_field_provenance(fields["assigned_person"], "user")
        if fields["project_or_site"]:
            provenance["project_or_site"] = self._build_field_provenance(fields["project_or_site"], "user")
        if fields["role_title"]:
            provenance["role_title"] = self._build_field_provenance(fields["role_title"], "user")
        if fields["custom_duty_clause"]:
            provenance["custom_duty_clause"] = self._build_field_provenance(fields["custom_duty_clause"], "user")
        provenance["document_date"] = self._build_field_provenance(
            fields["document_date"], extracted["document_date_source"]
        )
        if fields["start_date"]:
            provenance["start_date"] = self._build_field_provenance(
                fields["start_date"], extracted["start_date_source"] or "user"
            )
        if fields["delivery_date"]:
            provenance["delivery_date"] = self._build_field_provenance(
                fields["delivery_date"], extracted.get("delivery_date_source") or "user"
            )
        if fields["issuing_company"]:
            provenance["issuing_company"] = self._build_field_provenance(fields["issuing_company"], "user")
        if fields["signatory_name"]:
            provenance["signatory_name"] = self._build_field_provenance(fields["signatory_name"], "user")
        if fields["signatory_title"]:
            provenance["signatory_title"] = self._build_field_provenance(fields["signatory_title"], "user")
        if fields["tc_kimlik_no"]:
            provenance["tc_kimlik_no"] = self._build_field_provenance(
                fields["tc_kimlik_no"], "user", is_sensitive=True
            )

        # Kurum profillerinden ve arşivden aday firmaları derle
        candidate_firms = self._collect_candidate_firms(org_profiles, clusters, fields["project_or_site"])

        # Firma ve kurum profili eşleştirme
        firm_ambiguous = False
        selected_profile: Optional[dict[str, Any]] = None

        if fields["issuing_company"]:
            comp_norm = normalize_turkish(fields["issuing_company"].lower())
            for p in org_profiles:
                p_norm = normalize_turkish(p["legal_name"].lower())
                if comp_norm == p_norm or comp_norm in p_norm or p_norm in comp_norm:
                    selected_profile = p
                    break
        else:
            if len(candidate_firms) == 1:
                cf = candidate_firms[0]
                fields["issuing_company"] = cf["legal_name"]
                provenance["issuing_company"] = self._build_field_provenance(
                    cf["legal_name"],
                    cf["source"],
                    profile_id=cf.get("profile_id"),
                    doc_id=cf.get("doc_id"),
                    version_id=cf.get("version_id"),
                    file_name=cf.get("file_name"),
                )
                if cf.get("profile_id") is not None:
                    selected_profile = next(
                        (p for p in org_profiles if int(p["id"]) == int(cf["profile_id"])),
                        None,
                    )
            elif len(candidate_firms) >= 2:
                firm_ambiguous = True

        # Seçilen kurum profilinden yetkili ve şablon bilgilerini çek
        if selected_profile:
            if not fields["signatory_name"] and selected_profile.get("signatory_name"):
                fields["signatory_name"] = selected_profile["signatory_name"]
                provenance["signatory_name"] = self._build_field_provenance(
                    fields["signatory_name"], "org_profile", profile_id=selected_profile["id"]
                )
            if not fields["signatory_title"] and selected_profile.get("signatory_title"):
                fields["signatory_title"] = selected_profile["signatory_title"]
                provenance["signatory_title"] = self._build_field_provenance(
                    fields["signatory_title"], "org_profile", profile_id=selected_profile["id"]
                )

        # T.C. kimlik numarası zorunluluğunu belirle:
        # "T.C. ekleme" (tc_suppressed) her zaman önceliklidir ve kurum şablonunu geçersiz kılar!
        profile_requires_tc = bool(
            (selected_profile and selected_profile.get("require_tc_kimlik"))
            or (
                selected_profile is None
                and org_profiles
                and (
                    all(p.get("require_tc_kimlik") for p in org_profiles)
                    or any(p.get("is_default") and p.get("require_tc_kimlik") for p in org_profiles)
                )
            )
        )
        require_tc_kimlik = False if fields["tc_suppressed"] else bool(extracted["wants_tc_field"] or profile_requires_tc)

        # Arşivdeki tüm doğrulanabilir T.C. kaynaklarını topla
        archive_tc_sources = self._collect_candidate_tc_sources(clusters)
        distinct_tc_values = {s["tc_kimlik_no"] for s in archive_tc_sources}
        distinct_tc_docs = {(s["doc_id"], s["version_id"]) for s in archive_tc_sources}

        # Kişi doğrulaması, çelişen T.C. kaynakları ve adaş (aynı adlı iki farklı personel) tespiti
        corroborated_clusters = [c for c in clusters if c.get("has_corroborating_record")]
        active_clusters = corroborated_clusters if corroborated_clusters else clusters
        person_ambiguous = False
        tc_conflict = False
        verified_cluster: Optional[dict[str, Any]] = None
        candidate_persons: list[dict[str, Any]] = []

        # Aynı belgede farklı firma + farklı proje ile iki adaş personel mi, yoksa çelişen T.C. kaynağı mı?
        same_doc_distinct_homonyms = (
            len(distinct_tc_values) >= 2
            and len(distinct_tc_docs) == 1
            and len({normalize_turkish(str(s.get("company_name") or "").lower()) for s in archive_tc_sources if s.get("company_name")}) >= 2
            and len({normalize_turkish(str(s.get("project_or_site") or "").lower()) for s in archive_tc_sources if s.get("project_or_site")}) >= 2
        )
        has_conflicting_tc_sources = (
            len(distinct_tc_values) >= 2
            and (len(distinct_tc_docs) >= 2 or not same_doc_distinct_homonyms)
        )

        if has_conflicting_tc_sources and require_tc_kimlik and not fields["tc_kimlik_no"]:
            # KURAL 1: Aynı kişi için belgeye alınacak iki farklı T.C. varsa proje/firma benzerliğiyle ASLA otomatik seçme!
            tc_conflict = True
        elif len(active_clusters) == 1:
            cl = active_clusters[0]
            if cl.get("has_corroborating_record"):
                verified_cluster = cl
        elif len(active_clusters) >= 2:
            if has_conflicting_tc_sources:
                # TC çelişkisi varken proje/firma benzerliğine bakıp otomatik seçim yapma
                verified_cluster = None
            else:
                proj_norm = normalize_turkish(fields["project_or_site"].lower())
                comp_norm = normalize_turkish(fields["issuing_company"].lower())
                narrowed = [
                    c
                    for c in active_clusters
                    if (
                        (proj_norm and c.get("project_norm") and (proj_norm in c["project_norm"] or c["project_norm"] in proj_norm))
                        or (comp_norm and c.get("company_norm") and (comp_norm in c["company_norm"] or c["company_norm"] in comp_norm))
                    )
                ]
                if len(narrowed) == 1 and narrowed[0].get("has_corroborating_record"):
                    verified_cluster = narrowed[0]
                else:
                    person_ambiguous = True
                    for idx, c in enumerate(active_clusters, start=1):
                        distinguishing = [
                            str(x)
                            for x in (
                                c.get("company_name"),
                                c.get("project_or_site"),
                                c.get("role"),
                            )
                            if x
                        ]
                        if not distinguishing and c.get("file_name"):
                            distinguishing.append(f"Belge: {c['file_name']}")
                        label = (
                            f"{c['person_name']} — {' · '.join(distinguishing)}"
                            if distinguishing
                            else f"{c['person_name']} (Kayıt #{idx})"
                        )
                        candidate_persons.append(
                            {
                                "option_id": c["cluster_id"],
                                "label": label,
                                "person_name": c["person_name"],
                                "company_name": c.get("company_name") or "",
                                "project_or_site": c.get("project_or_site") or "",
                                "tc_kimlik_no": c.get("tc_kimlik_no") or "",
                                "doc_id": c.get("doc_id"),
                                "version_id": c.get("version_id"),
                                "version_number": c.get("version_number", 1),
                                "modified_at": c.get("modified_at") or "",
                                "file_name": c.get("file_name") or "",
                                "page_number": c.get("page_number"),
                                "sheet_name": c.get("sheet_name"),
                                "row_index": c.get("row_index"),
                            }
                        )

        # Doğrulanmış tek kişi varsa ve TC çelişkisi yoksa arşivden doğrulanmış TC'yi çek
        if verified_cluster is not None and not tc_conflict:
            provenance["assigned_person"] = self._build_field_provenance(
                fields["assigned_person"],
                "archive",
                doc_id=verified_cluster.get("doc_id"),
                version_id=verified_cluster.get("version_id"),
                version_number=verified_cluster.get("version_number"),
                modified_at=verified_cluster.get("modified_at"),
                file_name=verified_cluster.get("file_name"),
                page_number=verified_cluster.get("page_number"),
                sheet_name=verified_cluster.get("sheet_name"),
                row_index=verified_cluster.get("row_index"),
            )
            if require_tc_kimlik and not fields["tc_kimlik_no"] and verified_cluster.get("tc_kimlik_no"):
                fields["tc_kimlik_no"] = verified_cluster["tc_kimlik_no"]
                provenance["tc_kimlik_no"] = self._build_field_provenance(
                    verified_cluster["tc_kimlik_no"],
                    "archive",
                    doc_id=verified_cluster.get("doc_id"),
                    version_id=verified_cluster.get("version_id"),
                    version_number=verified_cluster.get("version_number"),
                    modified_at=verified_cluster.get("modified_at"),
                    file_name=verified_cluster.get("file_name"),
                    page_number=verified_cluster.get("page_number"),
                    sheet_name=verified_cluster.get("sheet_name"),
                    row_index=verified_cluster.get("row_index"),
                    is_sensitive=True,
                )

        asks_before_official = any(
            p in normalize_turkish((question or "").lower().replace("’", "'"))
            for p in _ASK_BEFORE_PHRASES
        )
        need_official_date_pref = bool(
            asks_before_official
            and not fields.get("date_suppressed")
            and extracted.get("document_date_source") == "blank_template"
        )

        options_context = {
            "person_ambiguous": person_ambiguous,
            "candidate_persons": candidate_persons,
            "tc_conflict": tc_conflict,
            "has_conflicting_tc_sources": has_conflicting_tc_sources,
            "archive_tc_sources": archive_tc_sources,
            "tc_manual_requested": False,
            "firm_ambiguous": firm_ambiguous,
            "candidate_firms": candidate_firms,
            "wants_immediate_blank_pdf": bool(extracted["wants_immediate_blank_pdf"]),
            "ask_official_date_pref": need_official_date_pref,
            "pending_manual_date": False,
        }

        document_id = f"doc_{uuid.uuid4().hex[:12]}"
        enriched_citations = enrich_citations(citations, catalog=self.catalog)
        draft = self.catalog.create_official_document_draft(
            document_id=document_id,
            task_id=task_id,
            session_id=session_id,
            document_type="official_letter",
            user_request=question,
            status="collecting",
            fields=fields,
            provenance=provenance,
            options_context=options_context,
            citations=enriched_citations,
            save_to_desktop=save_to_desktop,
            require_tc_kimlik=require_tc_kimlik,
        )

        # Kullanıcı hemen boşluklu taslak PDF istediyse eksik alanları bildirerek hemen üret
        if extracted["wants_immediate_blank_pdf"]:
            missing_list = self._describe_missing_fields(draft)
            return self._complete_draft_and_generate_pdf(
                draft=draft,
                missing_fields_note=missing_list,
                append_chat_message=False,
                now=now,
            )

        # Sıradaki eksik/belirsiz alan için soru kartı gerekiyor mu?
        next_q_spec = self._determine_next_question_spec(draft)
        if next_q_spec is not None:
            q_row = self.catalog.create_official_document_question(
                question_id=f"q_{uuid.uuid4().hex[:10]}",
                document_id=document_id,
                task_id=task_id,
                session_id=session_id,
                field_id=next_q_spec["field_id"],
                prompt_text=next_q_spec["prompt_text"],
                field_label=next_q_spec["field_label"],
                options=next_q_spec["options"],
                allow_free_text=True,
                free_text_placeholder=next_q_spec["free_text_placeholder"],
                is_sensitive=next_q_spec["is_sensitive"],
            )
            card = self._question_row_to_card_payload(q_row, draft)
            answer_text = next_q_spec["chat_message"]
            warnings = [next_q_spec["warning_summary"]]
            contract = finalize_contract_fields(
                mode="official_document:clarification",
                knowledge_type="archive" if enriched_citations else "general",
                answer_text=answer_text,
                citations=enriched_citations,
                catalog=self.catalog,
                warnings=warnings,
                abstained=False,
                verified=False,
                missing_evidence=True,
                needs_clarification=True,
                extra_coverage={
                    "provider_used": "official_document_workflow",
                    "document_id": document_id,
                    "task_id": task_id,
                    "field_provenance": self._safe_provenance_summary(draft["provenance"]),
                },
            )
            return {
                "question": question,
                "answer_text": answer_text,
                "provider_used": "official_document_workflow",
                "citations": contract["citations"],
                "security_notes": [f"Resmî belge taslağı başlatıldı ({document_id}); eksik/belirsiz alan bekleniyor."],
                "thinking": "",
                "executed_scripts": [],
                "pdf_export": None,
                "file_exports": [],
                "status": "needs_clarification",
                "coverage": contract["coverage"],
                "calculations": [],
                "warnings": contract["warnings"],
                "task_id": task_id,
                "document_id": document_id,
                "interactive_cards": [card],
                "provenance": self._safe_provenance_summary(draft["provenance"]),
            }

        # Tüm zorunlu alanlar hazır -> tek seferde PDF üret!
        return self._complete_draft_and_generate_pdf(
            draft=draft,
            missing_fields_note=[],
            append_chat_message=False,
            now=now,
        )

    def _resolve_prior_session_content(
        self,
        session_id: Optional[str],
        current_question: str,
    ) -> str:
        """Oturumda dönüştürülmek istenen bir önceki kullanıcı veya asistan metnini döndürür."""
        sid = (session_id or "").strip()
        if not sid:
            return ""
        try:
            recent = self.catalog.get_recent_chat_history(sid, limit_messages=6)
        except Exception:
            return ""
        if not recent:
            return ""
        cur_norm = normalize_turkish((current_question or "").strip().lower())
        # Son mesaj mevcut kullanıcı mesajının kendisiyse ondan bir öncekilere bak
        for msg in reversed(recent):
            content = str(msg.get("content") or "").strip()
            if not content:
                continue
            c_norm = normalize_turkish(content.lower())
            if c_norm == cur_norm:
                continue
            if "pdf'sini hazırlamadan önce" in content.lower() or "tercihini seçin" in content.lower():
                continue
            return content
        return ""

    def _synthesize_archive_backed_content(self, question: str) -> dict[str, Any]:
        """Kullanıcının isteği arşivdeki belgelere dayanıyorsa (örn. iki belgeyi karşılaştırma, kaynak sayfalı özet)
        özel rapor şablonu eklemeden arşiv kanıtlarını, sayısal/süre farklarını, etki açıklamasını ve kaynak sayfalarını derler."""
        q_raw = (question or "").strip()
        if not q_raw:
            return {"title": "", "markdown": "", "citations": []}

        q_norm = normalize_turkish(q_raw.lower().replace("’", "'"))
        archive_stop_words = {
            "bu", "iki", "uc", "dort", "belge", "belgedeki", "belgelerdeki", "belgeleri",
            "dokuman", "dokumandaki", "arsiv", "arsivdeki", "dosya", "dosyadaki",
            "karsilastir", "karsilastirma", "karsilastirmasi", "fark", "farki", "farkin",
            "ise", "etki", "etkisi", "etkisini", "bir", "paragraf", "paragrafla", "acikla",
            "kaynak", "sayfa", "sayfalar", "sayfalarini", "sayfasini", "goster", "belirt",
            "pdf", "olarak", "ver", "hazirla", "olustur", "kaydet", "indir", "yap",
            "once", "bana", "sor", "tercih", "tercihleri", "resmi", "sade", "uslup",
            "turkce", "ingilizce", "tarihsiz", "tarih", "imza", "imzasiz", "imzali",
            "ve", "ile", "icin", "de", "da", "mi", "mu", "ne", "nasil", "olan",
        }
        raw_tokens = [
            tok for tok in re.findall(r"[a-z0-9]{3,}", q_norm)
            if tok not in archive_stop_words and not tok.isdigit()
        ]
        # Kök/önek eşleşmesi için 4-6 karakterlik kökler
        token_stems = [tok[:6] if len(tok) > 6 else tok[:4] for tok in raw_tokens if len(tok) >= 4]

        has_archive_intent = bool(
            re.search(
                r"\b(?:bu\s+iki\s+belge\w*|iki\s+belge\w*|belgedeki|belgelerdeki|arsivdeki|karsilastir\w*|kaynak\s+sayfa\w*)\b",
                q_norm,
            )
        )
        if not raw_tokens and not has_archive_intent:
            return {"title": "", "markdown": "", "citations": []}

        try:
            doc_rows = self.catalog._conn.execute(
                """
                SELECT d.id AS doc_id, d.file_name, d.file_path,
                       d.modified_at AS doc_modified_at,
                       dv.id AS version_id, dv.version_number,
                       dv.modified_at AS version_modified_at
                FROM documents d
                JOIN document_versions dv ON dv.doc_id = d.id AND dv.is_active = 1
                WHERE d.is_deleted = 0
                ORDER BY d.id ASC
                """
            ).fetchall()
        except Exception:
            return {"title": "", "markdown": "", "citations": []}

        if not doc_rows:
            return {"title": "", "markdown": "", "citations": []}

        # Her aktif belgedeki en alakalı chunk/satırları puanla
        doc_matches: list[dict[str, Any]] = []
        for drow in doc_rows:
            doc_id = int(drow["doc_id"])
            ver_id = int(drow["version_id"])
            file_name = str(drow["file_name"] or f"Belge_{doc_id}")
            file_path = str(drow["file_path"] or "")
            ver_num = int(drow["version_number"] or 1)
            fn_norm = normalize_turkish(file_name.lower())

            chunk_rows = self.catalog._conn.execute(
                """
                SELECT id AS chunk_id, page_number, text AS content
                FROM chunks
                WHERE doc_id = ? AND version_id = ?
                ORDER BY COALESCE(page_number, 1) ASC, chunk_index ASC
                """,
                (doc_id, ver_id),
            ).fetchall()

            best_chunks: list[dict[str, Any]] = []
            for crow in chunk_rows:
                c_text = str(crow["content"] or "").strip()
                if not c_text:
                    continue
                c_norm = normalize_turkish(c_text.lower())
                score = 0
                matched_terms: set[str] = set()
                for tok in raw_tokens:
                    if tok in c_norm or tok in fn_norm:
                        score += 4
                        matched_terms.add(tok)
                for stem in token_stems:
                    if stem and (stem in c_norm or stem in fn_norm):
                        score += 2
                        matched_terms.add(stem)

                if score > 0 or (has_archive_intent and len(doc_rows) <= 4 and not raw_tokens):
                    best_chunks.append(
                        {
                            "chunk_id": int(crow["chunk_id"]),
                            "page_number": int(crow["page_number"]) if crow["page_number"] is not None else 1,
                            "sheet_name": "",
                            "section_title": "",
                            "content": c_text,
                            "score": score,
                            "matched_count": len(matched_terms),
                        }
                    )


            if not best_chunks:
                continue

            best_chunks.sort(key=lambda x: (-x["matched_count"], -x["score"], x["page_number"]))
            top_chunk = best_chunks[0]
            # Eğer sorguda özel terimler varsa ve hiçbir terim eşleşmediyse (ve açık arşiv niyeti de yoksa) atla
            if not has_archive_intent and top_chunk["matched_count"] < max(1, len(raw_tokens)):
                continue

            # Ayırt edici nitelik (örn. ilçe/yer adı: Bayrampaşa vs Fatih) varsa ve aday belgede hiç geçmiyorsa adaş sızmasını önle
            try:
                from services.query_planner_service import QueryPlannerService

                _t_ent, _c_ent, _t_qual = QueryPlannerService._extract_target_entity_and_qualifier(q_raw)
                if _t_qual:
                    _qual_tokens = [
                        qt for qt in re.findall(r"[a-z0-9]{3,}", normalize_turkish(_t_qual.lower()))
                        if qt
                    ]
                    _doc_blob = normalize_turkish(f"{file_name} {top_chunk['content']}".lower())
                    if _qual_tokens and not all(qt in _doc_blob for qt in _qual_tokens):
                        continue
            except Exception:
                pass

            doc_matches.append(
                {
                    "doc_id": doc_id,
                    "version_id": ver_id,
                    "version_number": ver_num,
                    "file_name": file_name,
                    "file_path": file_path,
                    "page_number": top_chunk["page_number"],
                    "sheet_name": top_chunk["sheet_name"],
                    "section_title": top_chunk["section_title"],
                    "content": top_chunk["content"],
                    "score": top_chunk["score"],
                    "matched_count": top_chunk["matched_count"],
                }
            )

        if not doc_matches:
            return {"title": "", "markdown": "", "citations": []}

        # Açık arşiv karşılaştırma / kaynak sayfa niyeti yoksa yalnızca çok güçlü eşleşmede devreye gir
        if not has_archive_intent and max(m["score"] for m in doc_matches) < 8:
            return {"title": "", "markdown": "", "citations": []}

        doc_matches.sort(key=lambda x: (-x["matched_count"], -x["score"], x["doc_id"]))
        if "iki belge" in q_norm and len(doc_matches) > 2:
            selected_docs = doc_matches[:2]
        else:
            selected_docs = doc_matches[:4]

        # Her belgeden konuyla en alakalı cümleleri ve sayısal/birimli değerleri çıkar
        measure_rx = re.compile(
            r"(\d+(?:[.,]\d+)?)\s*(takvim\s+g[uü]n[uü]|i[şs]\s+g[uü]n[uü]|g[uü]n|hafta|ay|y[ıi]l|saat|%|tl|usd|eur|m2|m3|ton|adet)\b",
            re.IGNORECASE,
        )

        extracted_findings: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []

        for dm in selected_docs:
            raw_content = dm["content"]
            sentences = [
                s.strip()
                for s in re.split(r"(?<=[.!?])\s+|\n+", raw_content)
                if s.strip()
            ]
            relevant_sents: list[str] = []
            for s in sentences:
                s_norm = normalize_turkish(s.lower())
                if any(st in s_norm for st in token_stems) or measure_rx.search(s):
                    relevant_sents.append(s)
            if not relevant_sents:
                relevant_sents = sentences[:2] if sentences else [raw_content]

            snippet = " ".join(relevant_sents[:3]).strip()
            measures: list[tuple[float, str, str]] = []
            for m in measure_rx.finditer(snippet):
                num_str = m.group(1).replace(",", ".")
                try:
                    num_val = float(num_str)
                except ValueError:
                    continue
                unit_str = re.sub(r"\s+", " ", m.group(2).strip())
                full_phrase = f"{m.group(1)} {unit_str}"
                measures.append((num_val, unit_str, full_phrase))

            page_no = int(dm["page_number"] or 1)
            extracted_findings.append(
                {
                    "doc_id": dm["doc_id"],
                    "version_id": dm["version_id"],
                    "version_number": dm["version_number"],
                    "file_name": dm["file_name"],
                    "page_number": page_no,
                    "snippet": snippet,
                    "measures": measures,
                }
            )
            citations.append(
                {
                    "doc_id": dm["doc_id"],
                    "version_id": dm["version_id"],
                    "version_number": dm["version_number"],
                    "file_name": dm["file_name"],
                    "file_path": dm["file_path"],
                    "page_number": page_no,
                    "sheet_name": dm["sheet_name"] or None,
                    "excerpt": snippet[:280],
                }
            )

        # Başlığı kullanıcının isteğinden türet
        title = derive_clean_pdf_title("", user_request=q_raw, fallback_title="Belge Karşılaştırma ve Değerlendirme")

        wants_comparison = any(w in q_norm for w in ("karsilastir", "fark", "etki", "iki belge"))
        md_lines: list[str] = []
        if wants_comparison and len(extracted_findings) >= 2:
            md_lines.append("| Belge | Tespit Edilen Süre / Bulgu | Kaynak Sayfa |")
            md_lines.append("| --- | --- | --- |")
            for ef in extracted_findings:
                val_disp = ef["measures"][0][2] if ef["measures"] else ef["snippet"][:110]
                safe_val = str(val_disp).replace("|", "/")
                safe_fn = str(ef["file_name"]).replace("|", "/")
                md_lines.append(f"| {safe_fn} | {safe_val} | Sayfa {ef['page_number']} |")
            f1, f2 = extracted_findings[0], extracted_findings[1]
            m1 = f1["measures"][0] if f1["measures"] else None
            m2 = f2["measures"][0] if f2["measures"] else None
            if isinstance(m1, tuple) and isinstance(m2, tuple):
                val1, unit1, phrase1 = m1
                val2, unit2, phrase2 = m2
                diff_val = abs(val2 - val1)
                diff_str = str(int(diff_val)) if diff_val.is_integer() else f"{diff_val:.1f}"
                direction = "uzama / artış" if val2 > val1 else ("kısalma / azalma" if val2 < val1 else "değişim")
                md_lines.append(f"| Fark | {diff_str} {unit2} ({direction}) | Sayfa {f1['page_number']} / Sayfa {f2['page_number']} |")
                md_lines.append("")
                md_lines.append(
                    f"{f1['file_name']} (Sayfa {f1['page_number']}) belgesinde belirtilen **{phrase1}** ile "
                    f"{f2['file_name']} (Sayfa {f2['page_number']}) belgesinde yer alan **{phrase2}** "
                    f"karşılaştırıldığında iki belge arasında **{diff_str} {unit2}** ({phrase1} → {phrase2}) "
                    f"düzeyinde {direction} bulunduğu görülmektedir. İki kaynak arasındaki bu fark; iş programının, "
                    f"saha kaynak ve ekip planlamasının, tedarik zinciri ile hakediş/teslim takviminin "
                    f"güncellenmesini doğrudan etkilemekte olup saha koordinasyonunun ve sözleşmesel taahhütlerin "
                    f"bu fark dikkate alınarak revize edilmesini gerektirir."
                )
            else:
                md_lines.append("")
                md_lines.append(
                    f"{f1['file_name']} (Sayfa {f1['page_number']}) ile {f2['file_name']} (Sayfa {f2['page_number']}) "
                    f"belgelerindeki hükümler karşılaştırıldığında tespit edilen farklılık; iş programını, "
                    f"saha ve kaynak planlamasını ve uygulama takvimini doğrudan etkilemektedir."
                )
        else:
            for ef in extracted_findings:
                md_lines.append(
                    f"- **{ef['file_name']} (Sayfa {ef['page_number']}):** {ef['snippet']}"
                )

        # Kaynak sayfaları açıkça listele
        md_lines.append("")
        md_lines.append("**Kaynak Sayfalar:**")
        for ef in extracted_findings:
            md_lines.append(f"- {ef['file_name']} — Sayfa {ef['page_number']}")

        return {
            "title": title,
            "markdown": "\n".join(md_lines).strip(),
            "citations": citations,
        }

    def start_general_pdf_workflow(
        self,
        *,
        question: str,
        task_id: str,
        session_id: Optional[str] = None,
        save_to_desktop: bool = False,
        now: Optional[datetime] = None,
        prior_content: Optional[str] = None,
    ) -> dict[str, Any]:
        """Genel PDF isteğinde ilk isteği, önceki sohbet içeriğini ve arşiv bağlamını koruyarak tercihleri toplar."""
        eff_prior = prior_content if prior_content is not None else self._resolve_prior_session_content(session_id, question)
        gprefs = detect_general_pdf_preferences(question, now=now, prior_content=eff_prior)
        archive_synth = self._synthesize_archive_backed_content(question)
        archive_citations = enrich_citations(archive_synth.get("citations") or [], catalog=self.catalog)

        fields: dict[str, Any] = {
            "language": gprefs["language"],
            "tone": gprefs["tone"],
            "include_signature": gprefs["include_signature"],
            "date_pref": gprefs["date_pref"],
            "custom_date": gprefs["custom_date"] or "",
            "start_date": gprefs.get("start_date") or "",
            "delivery_date": gprefs.get("delivery_date") or "",
            "is_simple_list": bool(gprefs["is_simple_list"]),
            "is_blank_template": bool(gprefs.get("is_blank_template")),
            "user_items": list(gprefs.get("extracted_items") or []),
            "user_body_content": str(gprefs.get("extracted_body") or ""),
            "prior_content": eff_prior,
            "archive_markdown": str(archive_synth.get("markdown") or ""),
            "topic_title": str(archive_synth.get("title") or "").strip()
            or derive_clean_pdf_title("", user_request=question, fallback_title=question[:80]),
        }
        provenance: dict[str, Any] = {}
        if fields["language"] is not None:
            provenance["language"] = self._build_field_provenance(fields["language"], "user")
        if fields["tone"] is not None:
            provenance["tone"] = self._build_field_provenance(fields["tone"], "user")
        if fields["include_signature"] is not None:
            provenance["include_signature"] = self._build_field_provenance(
                "Ekle" if fields["include_signature"] else "Ekleme", "user"
            )
        if fields["date_pref"] is not None:
            provenance["date_pref"] = self._build_field_provenance(
                fields["custom_date"] or fields["date_pref"], "user"
            )
        if fields["user_items"]:
            provenance["user_items"] = self._build_field_provenance(
                ", ".join(f"{it['quantity']} {it['item']}" for it in fields["user_items"]),
                "user",
            )
        elif fields["user_body_content"]:
            provenance["user_body_content"] = self._build_field_provenance(
                fields["user_body_content"][:160],
                "user",
            )

        options_context = {
            "relevant_prefs": list(gprefs["missing_prefs"]),
            "is_simple_list": bool(gprefs["is_simple_list"]),
            "is_blank_template": bool(gprefs.get("is_blank_template")),
            "pending_manual_language": False,
            "pending_manual_date": False,
        }

        document_id = f"doc_{uuid.uuid4().hex[:12]}"
        draft = self.catalog.create_official_document_draft(
            document_id=document_id,
            task_id=task_id,
            session_id=session_id,
            document_type="general_pdf",
            user_request=question,
            status="collecting",
            fields=fields,
            provenance=provenance,
            options_context=options_context,
            citations=archive_citations,
            save_to_desktop=save_to_desktop,
            require_tc_kimlik=False,
        )

        next_q_spec = self._determine_next_question_spec(draft)
        if next_q_spec is not None:
            q_row = self.catalog.create_official_document_question(
                question_id=f"q_{uuid.uuid4().hex[:10]}",
                document_id=document_id,
                task_id=task_id,
                session_id=session_id,
                field_id=next_q_spec["field_id"],
                prompt_text=next_q_spec["prompt_text"],
                field_label=next_q_spec["field_label"],
                options=next_q_spec["options"],
                allow_free_text=True,
                free_text_placeholder=next_q_spec["free_text_placeholder"],
                is_sensitive=False,
            )
            card = self._question_row_to_card_payload(q_row, draft)
            answer_text = next_q_spec["chat_message"]
            warnings = [next_q_spec["warning_summary"]]
            contract = finalize_contract_fields(
                mode="general_pdf:clarification",
                knowledge_type="archive" if archive_citations else "general",
                answer_text=answer_text,
                citations=archive_citations,
                catalog=self.catalog,
                warnings=warnings,
                abstained=False,
                verified=False,
                missing_evidence=False,
                needs_clarification=True,
                extra_coverage={
                    "provider_used": "general_pdf_workflow",
                    "document_id": document_id,
                    "task_id": task_id,
                    "field_provenance": self._safe_provenance_summary(draft["provenance"]),
                },
            )
            return {
                "question": question,
                "answer_text": answer_text,
                "provider_used": "general_pdf_workflow",
                "citations": contract["citations"],
                "security_notes": [f"PDF tercih toplama akışı başlatıldı ({document_id})."],
                "thinking": "",
                "executed_scripts": [],
                "pdf_export": None,
                "file_exports": [],
                "status": "needs_clarification",
                "coverage": contract["coverage"],
                "calculations": [],
                "warnings": contract["warnings"],
                "task_id": task_id,
                "document_id": document_id,
                "interactive_cards": [card],
                "provenance": self._safe_provenance_summary(draft["provenance"]),
            }

        return self._complete_general_pdf_draft(
            draft=draft,
            append_chat_message=False,
            now=now,
        )

    # ------------------------------------------------------------------
    # Soru Kartı Planlama ve Yanıt İşleme (İdempotent + Kalıcı)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_field_skipped(draft: dict[str, Any], field_id: str) -> bool:
        prov = (draft.get("provenance") or {}).get(field_id) or {}
        return prov.get("source") in {"user_skipped", "blank"}

    def _describe_missing_fields(self, draft: dict[str, Any]) -> list[str]:
        if draft.get("document_type") == "general_pdf":
            return []
        fields = draft.get("fields") or {}
        ctx = draft.get("options_context") or {}
        missing: list[str] = []
        if ctx.get("person_ambiguous"):
            missing.append("Görevlendirilen kişi (arşivde aynı adlı birden fazla kayıt bulundu)")
        elif not fields.get("assigned_person"):
            missing.append("Görevlendirilen kişi adı soyadı")
        if ctx.get("tc_conflict") and not fields.get("tc_kimlik_no"):
            missing.append("T.C. kimlik numarası (çelişen arşiv kaynakları nedeniyle seçim bekleniyor)")
        elif draft.get("require_tc_kimlik") and not fields.get("tc_kimlik_no"):
            missing.append("T.C. kimlik numarası")
        if not fields.get("issuing_company"):
            missing.append("Düzenleyen firmanın tam ticari unvanı")
        if not fields.get("signatory_name"):
            missing.append("İmza yetkilisi adı ve unvanı")
        return missing

    @staticmethod
    def _match_tc_source_free_text(
        raw_text: str,
        tc_sources: list[dict[str, Any]],
    ) -> Optional[dict[str, Any]]:
        """Serbest yanıtta hangi T.C. kaynağının seçildiğini belirsizliğe yer bırakmadan eşleştirir."""
        if not raw_text or not tc_sources:
            return None
        txt = raw_text.strip()
        norm = normalize_turkish(txt.lower().replace("’", "'"))
        if not norm:
            return None

        # 1. Kesin sıra numarası eşleşmesi ("1", "2", "1. kaynak", "birinci", "ikinci", "ilk", "son")
        ord_idx: Optional[int] = None
        if re.fullmatch(r"\d+", norm):
            num = int(norm)
            if 1 <= num <= len(tc_sources):
                ord_idx = num - 1
        elif re.search(r"\b(?:1\.?\s*(?:kaynak|belge|secenek)?|birinci|ilk\s*(?:kaynak|belge|secenek)?)\b", norm) and not re.search(
            r"\b(?:2\.?|ikinci|3\.?|ucuncu)\b", norm
        ):
            ord_idx = 0
        elif re.search(r"\b(?:2\.?\s*(?:kaynak|belge|secenek)?|ikinci)\b", norm) and not re.search(
            r"\b(?:1\.?|birinci|3\.?|ucuncu)\b", norm
        ):
            if len(tc_sources) >= 2:
                ord_idx = 1
        elif re.search(r"\b(?:3\.?\s*(?:kaynak|belge|secenek)?|ucuncu)\b", norm) and not re.search(
            r"\b(?:1\.?|birinci|2\.?|ikinci)\b", norm
        ):
            if len(tc_sources) >= 3:
                ord_idx = 2
        if ord_idx is not None:
            return tc_sources[ord_idx]

        # 2. Belge adı, dosya kökü, sürüm, tarih, sayfa/satır veya son 4 hane ipuçlarıyla benzersiz eşleşme
        four_digit_tokens = set(re.findall(r"(?<!\d)(\d{4})(?!\d)", txt))
        matched_indices: set[int] = set()
        for idx, src in enumerate(tc_sources):
            fname = str(src.get("file_name") or "")
            fname_norm = normalize_turkish(fname.lower())
            stem_norm = normalize_turkish(Path(fname).stem.lower()) if fname else ""
            ver_num = int(src.get("version_number") or 1)
            date_short = str(src.get("date_short") or "").strip()
            year_part = date_short[-4:] if len(date_short) >= 4 and date_short[-4:].isdigit() else ""
            last4 = str(src.get("last4") or "").strip()
            page_no = src.get("page_number")
            row_no = src.get("row_index")
            sheet_norm = normalize_turkish(str(src.get("sheet_name") or "").lower())

            cues = 0
            if fname_norm and fname_norm in norm:
                cues += 3
            elif stem_norm and len(stem_norm) >= 4 and stem_norm in norm:
                cues += 3
            else:
                # Belge adındaki ayırt edici kelimeler (en az 4 harf, diğer kaynaklarda yoksa)
                other_stems = [
                    normalize_turkish(Path(str(o.get("file_name") or "")).stem.lower())
                    for j, o in enumerate(tc_sources)
                    if j != idx
                ]
                stem_words = [w for w in re.split(r"[^a-z0-9]+", stem_norm) if len(w) >= 4]
                for sw in stem_words:
                    if re.search(rf"\b{re.escape(sw)}\b", norm) and not any(sw in os_ for os_ in other_stems):
                        cues += 2
                        break

            if last4 and last4 in four_digit_tokens:
                # Yıl ile çakışmıyorsa veya başka kaynakta bu son 4 hane yoksa güçlü ipucu
                other_last4 = {str(o.get("last4") or "") for j, o in enumerate(tc_sources) if j != idx}
                other_years = {
                    str(o.get("date_short") or "")[-4:]
                    for j, o in enumerate(tc_sources)
                    if j != idx and len(str(o.get("date_short") or "")) >= 4
                }
                if last4 not in other_last4 and (last4 not in other_years or "son 4" in norm or "*" in txt):
                    cues += 3

            if re.search(rf"\b(?:v{ver_num}|versiyon\s*{ver_num}|surum\s*{ver_num})\b", norm):
                other_vers = {int(o.get("version_number") or 1) for j, o in enumerate(tc_sources) if j != idx}
                if ver_num not in other_vers:
                    cues += 2

            if date_short and date_short in txt:
                other_dates = {str(o.get("date_short") or "") for j, o in enumerate(tc_sources) if j != idx}
                if date_short not in other_dates:
                    cues += 2
            elif year_part and year_part in four_digit_tokens:
                other_years = {
                    str(o.get("date_short") or "")[-4:]
                    for j, o in enumerate(tc_sources)
                    if j != idx and len(str(o.get("date_short") or "")) >= 4
                }
                if year_part not in other_years:
                    cues += 2

            if page_no is not None and re.search(rf"\b(?:sayfa|s\.?)\s*{int(page_no)}\b", norm):
                other_pages = {o.get("page_number") for j, o in enumerate(tc_sources) if j != idx}
                if page_no not in other_pages:
                    cues += 2

            if row_no is not None and re.search(rf"\bsatir\s*{int(row_no)}\b", norm):
                other_rows = {o.get("row_index") for j, o in enumerate(tc_sources) if j != idx}
                if row_no not in other_rows:
                    cues += 2

            if sheet_norm and len(sheet_norm) >= 3 and re.search(rf"\b{re.escape(sheet_norm)}\b", norm):
                other_sheets = {
                    normalize_turkish(str(o.get("sheet_name") or "").lower())
                    for j, o in enumerate(tc_sources)
                    if j != idx
                }
                if sheet_norm not in other_sheets:
                    cues += 2

            if cues > 0:
                matched_indices.add(idx)

        if len(matched_indices) == 1:
            return tc_sources[next(iter(matched_indices))]
        return None

    def _determine_next_question_spec(self, draft: dict[str, Any]) -> Optional[dict[str, Any]]:
        fields = draft.get("fields") or {}
        ctx = draft.get("options_context") or {}

        # 0. Genel PDF tercih toplama akışı (yalnızca ilgili ve cevaplanmamış alanlar!)
        if draft.get("document_type") == "general_pdf":
            relevant = list(ctx.get("relevant_prefs") or [])
            is_simple_list = bool(ctx.get("is_simple_list") or fields.get("is_simple_list"))
            topic_label = fields.get("topic_title") or "PDF belgesi"

            if ctx.get("pending_manual_language") and not fields.get("language"):
                return {
                    "field_id": "pdf_language_custom",
                    "field_label": "Dil (Diğer)",
                    "prompt_text": "Belgenin hazırlanacağı dili yazın.",
                    "options": [],
                    "free_text_placeholder": "Örn. Almanca, Fransızca…",
                    "is_sensitive": False,
                    "chat_message": f"**{topic_label}** belgesinin hangi dilde hazırlanacağını yazın.",
                    "warning_summary": "Belge dili bekleniyor.",
                }

            if "pdf_language" in relevant and fields.get("language") is None:
                return {
                    "field_id": "pdf_language",
                    "field_label": "Dil",
                    "prompt_text": "Belge hangi dilde hazırlansın?",
                    "options": [
                        {"option_id": "lang:tr", "label": "Türkçe", "action": "select"},
                        {"option_id": "lang:en", "label": "İngilizce", "action": "select"},
                        {"option_id": "lang:other", "label": "Diğer", "action": "manual_entry", "variant": "secondary"},
                    ],
                    "free_text_placeholder": "Dil yazın (örn. Türkçe, İngilizce, Almanca)…",
                    "is_sensitive": False,
                    "chat_message": f"**{topic_label}** PDF'sini hazırlamadan önce belge dilini seçin.",
                    "warning_summary": "PDF dili tercihi bekleniyor.",
                }

            if "pdf_tone" in relevant and fields.get("tone") is None:
                return {
                    "field_id": "pdf_tone",
                    "field_label": "Üslup",
                    "prompt_text": "Belgenin üslubu nasıl olsun?",
                    "options": [
                        {"option_id": "tone:formal", "label": "Resmî", "action": "select"},
                        {"option_id": "tone:plain", "label": "Sade", "action": "select"},
                    ],
                    "free_text_placeholder": "Resmî veya Sade yazın…",
                    "is_sensitive": False,
                    "chat_message": f"**{topic_label}** için belge üslubunu seçin.",
                    "warning_summary": "PDF üslup tercihi bekleniyor.",
                }

            if "pdf_signature" in relevant and (not is_simple_list) and fields.get("include_signature") is None:
                return {
                    "field_id": "pdf_signature",
                    "field_label": "İmza",
                    "prompt_text": "Belgeye imza alanı eklensin mi?",
                    "options": [
                        {"option_id": "sig:yes", "label": "Ekle", "action": "select"},
                        {"option_id": "sig:no", "label": "Ekleme", "action": "select", "variant": "secondary"},
                    ],
                    "free_text_placeholder": "Ekle veya Ekleme yazın…",
                    "is_sensitive": False,
                    "chat_message": f"**{topic_label}** belgesine imza alanı eklenip eklenmeyeceğini seçin.",
                    "warning_summary": "PDF imza tercihi bekleniyor.",
                }

            if ctx.get("pending_manual_date") and (fields.get("date_pref") != "custom" or not fields.get("custom_date")):
                return {
                    "field_id": "pdf_date_custom",
                    "field_label": "Tarih (Elle Giriş)",
                    "prompt_text": "Belgede yer alacak tarihi GG.AA.YYYY biçiminde yazın.",
                    "options": [
                        {"option_id": "date:none", "label": "Tarihsiz", "action": "select", "variant": "secondary"},
                    ],
                    "free_text_placeholder": "Örn. 15.06.2026",
                    "is_sensitive": False,
                    "chat_message": "Belgede görünmesini istediğiniz tarihi GG.AA.YYYY biçiminde yazın veya tarihsiz seçeneğini kullanın.",
                    "warning_summary": "Özel belge tarihi bekleniyor.",
                }

            if "pdf_date" in relevant and fields.get("date_pref") is None:
                return {
                    "field_id": "pdf_date",
                    "field_label": "Tarih",
                    "prompt_text": "Belge tarihi nasıl eklensin?",
                    "options": [
                        {"option_id": "date:today", "label": "Bugün", "action": "select"},
                        {"option_id": "date:blank", "label": "Gün ve ay boş", "action": "select"},
                        {"option_id": "date:none", "label": "Tarihsiz", "action": "select", "variant": "secondary"},
                        {"option_id": "date:custom", "label": "Kendim yazacağım", "action": "manual_entry", "variant": "secondary"},
                    ],
                    "free_text_placeholder": "Örn. Bugün, Tarihsiz veya 15.06.2026…",
                    "is_sensitive": False,
                    "chat_message": f"**{topic_label}** için tarih tercihini seçin.",
                    "warning_summary": "PDF tarih tercihi bekleniyor.",
                }

            # Kullanıcı çıplak bir sipariş/malzeme listesi istediyse (konu/kalem/metin yoksa ve boş form istemediyse) kalemleri sor
            norm_topic = normalize_turkish(str(topic_label).lower())
            bare_list_titles = {
                "siparis listesi",
                "malzeme siparis listesi",
                "malzeme listesi",
                "kontrol listesi",
                "alinacaklar listesi",
                "ihtiyac listesi",
                "order list",
                "belge",
                "pdf belgesi",
            }
            if (
                is_simple_list
                and not fields.get("is_blank_template")
                and not fields.get("user_items")
                and not fields.get("user_body_content")
                and not fields.get("archive_markdown")
                and norm_topic in bare_list_titles
                and not self._is_field_skipped(draft, "pdf_content")
            ):
                return {
                    "field_id": "pdf_content",
                    "field_label": "Liste Kalemleri",
                    "prompt_text": "Listede hangi kalemler ve miktarlar yer alsın?",
                    "options": [
                        {
                            "option_id": "leave_blank",
                            "label": "Boş şablon olarak üret",
                            "action": "leave_blank",
                            "variant": "secondary",
                        }
                    ],
                    "free_text_placeholder": "Örn. 3 çuval pirinç, 8 kutu eldiven…",
                    "is_sensitive": False,
                    "chat_message": f"**{topic_label}** için belgede yer alacak kalem ve miktarları yazın (veya boş şablon seçin).",
                    "warning_summary": "Liste kalemleri bekleniyor.",
                }

            return None


        person_label = fields.get("assigned_person") or "ilgili personel"
        project_label = fields.get("project_or_site") or "ilgili proje/şantiye"

        # 1. Aynı adlı birden fazla kişi belirsizliği
        if ctx.get("person_ambiguous") and not self._is_field_skipped(draft, "assigned_person_choice"):
            cand_persons = list(ctx.get("candidate_persons") or [])
            options = [
                {
                    "option_id": cp["option_id"],
                    "label": cp["label"],
                    "action": "select",
                }
                for cp in cand_persons
            ]
            msg = (
                f"Arşivde **{person_label}** adına birden fazla farklı personel kaydı bulundu. "
                f"Tahmin yürütmeden devam edebilmem için hangi kaydı kullanacağımı aşağıdan seçin "
                f"veya ayırt edici bilgi yazın."
            )
            return {
                "field_id": "assigned_person_choice",
                "field_label": "Görevlendirilen Kişi Seçimi",
                "prompt_text": f"Arşivde birden fazla {person_label} kaydı bulundu. Hangisini kullanayım?",
                "options": options,
                "free_text_placeholder": "Kişiyi ayırt edici bilgi (firma / proje / görev) yazın…",
                "is_sensitive": False,
                "chat_message": msg,
                "warning_summary": f"Aynı adlı birden fazla kayıt bulundu ({person_label}); seçim bekleniyor.",
            }

        # 2. Görevlendirilen kişi hiç yoksa
        if not fields.get("assigned_person") and not self._is_field_skipped(draft, "assigned_person"):
            msg = "Resmî atama yazısı için görevlendirilecek kişinin **adını ve soyadını** belirtin."
            return {
                "field_id": "assigned_person",
                "field_label": "Görevlendirilen Kişi",
                "prompt_text": "Görevlendirilecek kişinin adı soyadı nedir?",
                "options": [],
                "free_text_placeholder": "Adı Soyadı yazın…",
                "is_sensitive": False,
                "chat_message": msg,
                "warning_summary": "Görevlendirilen kişi adı eksik.",
            }

        # 2.5 Çelişen T.C. Kimlik Numarası Kaynakları (proje/firma benzerliğiyle ASLA otomatik seçme!)
        if (
            draft.get("require_tc_kimlik")
            and ctx.get("tc_conflict")
            and not fields.get("tc_kimlik_no")
            and not ctx.get("tc_manual_requested")
            and not self._is_field_skipped(draft, "tc_kimlik_no")
            and not self._is_field_skipped(draft, "tc_source_conflict")
        ):
            tc_sources = list(ctx.get("archive_tc_sources") or [])
            options = [self._build_safe_source_option(src) for src in tc_sources]
            options.append(
                {
                    "option_id": "manual_tc",
                    "label": "Numarayı kendim gireceğim",
                    "action": "manual_entry",
                    "kind": "manual_entry",
                    "variant": "secondary",
                }
            )
            options.append(
                {
                    "option_id": "leave_blank",
                    "label": "PDF’de boş bırak",
                    "action": "leave_blank",
                    "kind": "leave_blank",
                    "variant": "secondary",
                }
            )
            src_count_phrase = "iki" if len(tc_sources) == 2 else str(len(tc_sources))
            prompt_text = f"{person_label} için {src_count_phrase} kaynakta farklı kimlik bilgisi var. Hangi kaynağı esas alayım?"
            msg = (
                f"**{person_label}** için arşivdeki {src_count_phrase} kaynakta farklı T.C. kimlik numarası bulundu. "
                f"Otomatik seçim yapmadan devam edebilmem için esas alınacak kaynağı aşağıdan seçin, "
                f"numarayı kendiniz girin veya PDF’de boş bırakın."
            )
            return {
                "field_id": "tc_source_conflict",
                "field_label": "Bu belge için hangi kaynağı kullanalım?",
                "prompt_text": prompt_text,
                "options": options,
                "free_text_placeholder": "Kaynak adını, son 4 hanesini veya 11 haneli numarayı yazın…",
                "is_sensitive": True,
                "chat_message": msg,
                "warning_summary": f"{person_label} için çelişen T.C. kimlik kaynakları bulundu; kullanıcı seçimi bekleniyor.",
            }

        # 3. T.C. Kimlik No (yalnızca şablon/kurum profili veya kullanıcı istediyse!)
        if (
            draft.get("require_tc_kimlik")
            and not fields.get("tc_kimlik_no")
            and not self._is_field_skipped(draft, "tc_kimlik_no")
        ):
            msg = (
                f"Belge **T.C. kimlik numarası** alanı gerektiriyor ancak arşivde **{person_label}** "
                f"için güvenilir bir numara doğrulanamadı. Numarayı aşağıya yazabilir veya PDF’de boş bırakabilirsiniz."
                if not ctx.get("tc_manual_requested")
                else f"**{person_label}** için belgede kullanılacak 11 haneli T.C. kimlik numarasını aşağıya yazın."
            )
            return {
                "field_id": "tc_kimlik_no",
                "field_label": "T.C. Kimlik Numarası",
                "prompt_text": f"{person_label} için 11 haneli T.C. kimlik numarasını girin veya PDF’de boş bırakın.",
                "options": [
                    {
                        "option_id": "leave_blank",
                        "label": "PDF’de boş bırak",
                        "action": "leave_blank",
                        "kind": "leave_blank",
                        "variant": "secondary",
                    }
                ],
                "free_text_placeholder": "11 haneli T.C. kimlik numarası yazın…",
                "is_sensitive": True,
                "chat_message": msg,
                "warning_summary": "T.C. kimlik numarası arşivde doğrulanamadı; kullanıcı girişi veya boş bırakma onayı bekleniyor.",
            }

        # 4. Düzenleyen firma (eksik veya birden fazla aday firma varsa)
        if not fields.get("issuing_company") and not self._is_field_skipped(draft, "issuing_company"):
            cand_firms = list(ctx.get("candidate_firms") or [])
            if len(cand_firms) >= 2:
                options = [
                    {
                        "option_id": cf["option_id"],
                        "label": cf["legal_name"],
                        "action": "select",
                    }
                    for cf in cand_firms
                ]
                options.append(
                    {
                        "option_id": "leave_blank",
                        "label": "PDF’de boş bırak",
                        "action": "leave_blank",
                        "variant": "secondary",
                    }
                )
                msg = (
                    f"**{project_label}** için düzenleyen firma olarak birden fazla kayıt mevcut. "
                    f"Belgeyi hangi firmanın tam ticari unvanıyla düzenleyeyim?"
                )
                return {
                    "field_id": "issuing_company",
                    "field_label": "Düzenleyen Firma Unvanı",
                    "prompt_text": f"{project_label} için belgeyi hangi firma adına düzenleyeyim?",
                    "options": options,
                    "free_text_placeholder": "Farklı bir firma unvanı yaz…",
                    "is_sensitive": False,
                    "chat_message": msg,
                    "warning_summary": "Birden fazla düzenleyen firma seçeneği mevcut; seçim bekleniyor.",
                }
            else:
                msg = (
                    f"**{project_label}** için düzenleyen firmanın tam ticari unvanını ve imza yetkilisini "
                    f"doğrulayamadım. Hangi firma unvanını kullanayım? Dilerseniz PDF’de boş bırakarak "
                    f"imzaya hazır taslak oluşturabilirsiniz."
                )
                return {
                    "field_id": "issuing_company",
                    "field_label": "Düzenleyen Firma Unvanı",
                    "prompt_text": f"{project_label} için düzenleyen firmanın tam ticari unvanını girin.",
                    "options": [
                        {
                            "option_id": "leave_blank",
                            "label": "PDF’de boş bırak",
                            "action": "leave_blank",
                            "variant": "secondary",
                        }
                    ],
                    "free_text_placeholder": "Firmanın tam ticari unvanını yazın…",
                    "is_sensitive": False,
                    "chat_message": msg,
                    "warning_summary": "Düzenleyen firma unvanı ve imza yetkilisi doğrulanamadı.",
                }

        # 5. İmza yetkilisi (firma dolu, ancak yetkili adı hâlâ boş ve atlanmadıysa)
        if (
            fields.get("issuing_company")
            and not fields.get("signatory_name")
            and not self._is_field_skipped(draft, "signatory_name")
        ):
            msg = (
                f"**{fields['issuing_company']}** için belgeyi imzalayacak yetkili adı ve unvanı eksik. "
                f"Yetkili bilgisini yazabilir veya imza alanını boş bırakabilirsiniz."
            )
            return {
                "field_id": "signatory_name",
                "field_label": "İmza Yetkilisi",
                "prompt_text": f"{fields['issuing_company']} için imza yetkilisinin adı ve unvanı nedir?",
                "options": [
                    {
                        "option_id": "leave_blank",
                        "label": "PDF’de boş bırak",
                        "action": "leave_blank",
                        "variant": "secondary",
                    }
                ],
                "free_text_placeholder": "Örn. Ahmet Yılmaz, Genel Müdür",
                "is_sensitive": False,
                "chat_message": msg,
                "warning_summary": "İmza yetkilisi adı/unvanı eksik.",
            }

        # 6. Resmî yazıda kullanıcı "önce bana sor" dediyse tarih tercihini sor
        if ctx.get("pending_manual_date"):
            return {
                "field_id": "pdf_date_custom",
                "field_label": "Tarih (Elle Giriş)",
                "prompt_text": "Belgede yer alacak tarihi GG.AA.YYYY biçiminde yazın.",
                "options": [
                    {"option_id": "date:none", "label": "Tarihsiz", "action": "select", "variant": "secondary"},
                ],
                "free_text_placeholder": "Örn. 15.06.2026",
                "is_sensitive": False,
                "chat_message": "Belgede görünmesini istediğiniz tarihi GG.AA.YYYY biçiminde yazın veya tarihsiz seçeneğini kullanın.",
                "warning_summary": "Özel belge tarihi bekleniyor.",
            }

        if ctx.get("ask_official_date_pref"):
            return {
                "field_id": "pdf_date",
                "field_label": "Tarih",
                "prompt_text": "Belge tarihi nasıl eklensin?",
                "options": [
                    {"option_id": "date:today", "label": "Bugün", "action": "select"},
                    {"option_id": "date:blank", "label": "Gün ve ay boş", "action": "select"},
                    {"option_id": "date:none", "label": "Tarihsiz", "action": "select", "variant": "secondary"},
                    {"option_id": "date:custom", "label": "Kendim yazacağım", "action": "manual_entry", "variant": "secondary"},
                ],
                "free_text_placeholder": "Örn. Bugün, Tarihsiz veya 15.06.2026…",
                "is_sensitive": False,
                "chat_message": "Atama yazısı için tarih tercihini seçin.",
                "warning_summary": "Belge tarihi tercihi bekleniyor.",
            }

        return None

    @staticmethod
    def _build_safe_source_option(src: dict[str, Any]) -> dict[str, Any]:
        """Bir arşiv T.C. kaynağını ham 11 haneli numarayı ASLA sızdırmadan yapısal seçenek satırına çevirir."""
        masked = str(src.get("masked_tc") or "").strip()
        if not masked and src.get("tc_kimlik_no"):
            masked = mask_tc_kimlik_no(str(src["tc_kimlik_no"]))
        ver_num = int(src.get("version_number") or 1)
        date_short = str(src.get("date_short") or _format_source_date_short(src.get("modified_at")) or "").strip()
        loc_part = str(src.get("location_label") or "").strip()
        if not loc_part:
            if src.get("page_number") is not None:
                loc_part = f"Sayfa {src['page_number']}"
            elif src.get("sheet_name") and src.get("row_index") is not None:
                loc_part = f"{src['sheet_name']} · Satır {src['row_index']}"
            else:
                loc_part = "Sayfa 1"
        fname = str(src.get("file_name") or f"Belge #{src.get('doc_id') or ''}").strip()
        ver_part = f"v{ver_num}" + (f" · {date_short}" if date_short else "")
        label = str(src.get("label") or f"{fname} ({ver_part} · {loc_part}" + (f" · {masked}" if masked else "") + ")")
        return {
            "option_id": str(src.get("option_id") or ""),
            "label": label,
            "action": "select",
            "kind": "source",
            "doc_id": int(src["doc_id"]) if src.get("doc_id") is not None else None,
            "version_id": int(src["version_id"]) if src.get("version_id") is not None else None,
            "version_number": ver_num,
            "date_short": date_short,
            "file_name": fname,
            "page_number": int(src["page_number"]) if src.get("page_number") is not None else None,
            "sheet_name": str(src["sheet_name"]) if src.get("sheet_name") else None,
            "row_index": int(src["row_index"]) if src.get("row_index") is not None else None,
            "location_label": loc_part,
            "masked_tc": masked,
        }

    @staticmethod
    def _safe_provenance_summary(provenance: dict[str, Any]) -> dict[str, Any]:
        safe: dict[str, Any] = {}
        for k, v in (provenance or {}).items():
            if not isinstance(v, dict):
                continue
            item = dict(v)
            if k == "tc_kimlik_no" and item.get("value"):
                raw_v = str(item["value"])
                if not raw_v.startswith("*"):
                    item["value"] = mask_tc_kimlik_no(raw_v)
            safe[k] = item
        return safe

    def _question_row_to_card_payload(
        self,
        q_row: dict[str, Any],
        draft: dict[str, Any],
    ) -> dict[str, Any]:
        doc_type_val = str(draft.get("document_type") or "")
        is_general_pdf = doc_type_val == "general_pdf"
        is_bulk_research = doc_type_val == "bulk_research"
        is_validation_conflict = doc_type_val == "validation_conflict"
        is_person_field_table = doc_type_val == "person_field_table"
        is_entity_disambiguation = doc_type_val == "entity_disambiguation"
        fields = draft.get("fields") or {}
        options_ctx = draft.get("options_context") or {}
        if is_entity_disambiguation:
            doc_summary = {
                "topic_title": fields.get("topic_title") or "Varlık / Yer Netleştirme",
                "document_type": "entity_disambiguation",
                "core_entity": fields.get("core_entity") or "",
            }
        elif is_person_field_table:
            doc_summary = {
                "topic_title": fields.get("topic_title") or "Kişi Listesi Alan Doğrulaması",
                "document_type": "person_field_table",
                "person_name": options_ctx.get("person_name") or "",
                "row_index": options_ctx.get("row_index"),
                "table_task_id": fields.get("table_task_id") or q_row["task_id"],
            }
        elif is_bulk_research:
            doc_summary = {
                "topic_title": fields.get("topic_title") or "Toplu Arşiv Araştırması",
                "document_type": "bulk_research",
                "bulk_task_id": fields.get("bulk_task_id") or options_ctx.get("bulk_task_id") or q_row["task_id"],
            }
        elif is_general_pdf:
            doc_summary = {
                "topic_title": fields.get("topic_title") or "",
                "document_type": "general_pdf",
            }
        elif is_validation_conflict:
            doc_summary = {
                "topic_title": fields.get("topic_title") or "Doğrulama Çakışması",
                "document_type": "validation_conflict",
            }
        else:
            doc_summary = {
                "assigned_person": fields.get("assigned_person") or "",
                "project_or_site": fields.get("project_or_site") or "",
                "role_title": fields.get("role_title") or "",
            }
        raw_options = list(q_row.get("options") or [])
        hydrated_options: list[dict[str, Any]] = []
        field_id = q_row["field_id"]
        if field_id == "tc_source_conflict":
            src_by_id = {
                str(s.get("option_id") or ""): s
                for s in (options_ctx.get("archive_tc_sources") or [])
                if isinstance(s, dict) and s.get("option_id")
            }
            for opt in raw_options:
                if not isinstance(opt, dict):
                    continue
                oid = str(opt.get("option_id") or "")
                if oid in src_by_id:
                    hydrated_options.append(self._build_safe_source_option(src_by_id[oid]))
                elif oid == "manual_tc" or opt.get("action") == "manual_entry":
                    hydrated_options.append(
                        {
                            "option_id": "manual_tc",
                            "label": "Numarayı kendim gireceğim",
                            "action": "manual_entry",
                            "kind": "manual_entry",
                            "variant": "secondary",
                        }
                    )
                elif oid == "leave_blank" or opt.get("action") == "leave_blank":
                    hydrated_options.append(
                        {
                            "option_id": "leave_blank",
                            "label": "PDF’de boş bırak",
                            "action": "leave_blank",
                            "kind": "leave_blank",
                            "variant": "secondary",
                        }
                    )
                else:
                    safe_opt = {k: v for k, v in opt.items() if k != "tc_kimlik_no"}
                    hydrated_options.append(safe_opt)
        else:
            hydrated_options = [
                {k: v for k, v in opt.items() if k not in {"tc_kimlik_no", "field_value"}}
                for opt in raw_options
                if isinstance(opt, dict)
            ]

        selection_title = (
            str(q_row.get("field_label") or "Kişi için kaynak / değer seçimi")
            if (is_person_field_table or is_entity_disambiguation)
            else (
                "Bu belge için hangi kaynağı kullanalım?"
                if field_id == "tc_source_conflict"
                else q_row["field_label"]
            )
        )
        card_type = (
            "entity_disambiguation_question"
            if is_entity_disambiguation
            else (
                "person_field_conflict_question"
                if is_person_field_table
                else (
                    "bulk_scope_question"
                    if is_bulk_research
                    else (
                        "validation_conflict_question"
                        if is_validation_conflict
                        else ("general_pdf_question" if is_general_pdf else "official_document_question")
                    )
                )
            )
        )
        return {
            "card_type": card_type,
            "question_id": q_row["question_id"],
            "document_id": q_row["document_id"],
            "task_id": q_row["task_id"],
            "session_id": q_row.get("session_id"),
            "field_id": field_id,
            "field_label": selection_title,
            "selection_title": selection_title,
            "prompt": q_row["prompt_text"],
            "options": hydrated_options,
            "allow_free_text": bool(q_row.get("allow_free_text", True)),
            "free_text_placeholder": q_row.get("free_text_placeholder") or "Yanıtınızı yazın…",
            "is_sensitive": bool(q_row.get("is_sensitive", False)),
            "status": q_row["status"],
            "display_answer": q_row.get("display_answer"),
            "answered_source": q_row.get("answered_source"),
            "document_summary": doc_summary,
        }

    def create_entity_disambiguation_card(
        self,
        *,
        task_id: str,
        session_id: Optional[str],
        question: str,
        core_entity: str,
        prompt_text: str,
        candidates: Sequence[Any],
        allow_web_search: bool = True,
        allow_archive_search: bool = True,
        provider: Optional[str] = None,
        model: Optional[str] = None,
    ) -> dict[str, Any]:
        """Aynı isimli iki veya daha fazla yer/varlık bulunduğunda tek bir ayırt edici seçim kartı açar."""
        document_id = f"doc_{uuid.uuid4().hex[:12]}"
        question_id = f"q_{uuid.uuid4().hex[:10]}"
        clean_candidates: list[dict[str, Any]] = []
        options: list[dict[str, Any]] = []
        for idx, cand in enumerate(candidates, start=1):
            if not isinstance(cand, dict):
                continue
            label = str(cand.get("label") or cand.get("entity") or "").strip()
            if not label:
                continue
            oid = str(cand.get("option_id") or f"cand_{idx}").strip()
            opt_payload = {
                "option_id": oid,
                "label": label,
                "description": str(cand.get("description") or "").strip(),
                "entity": str(cand.get("entity") or label).strip(),
                "qualifier": str(cand.get("qualifier") or "").strip(),
                "doc_id": cand.get("doc_id"),
                "action": "select",
            }
            if idx > 1:
                opt_payload["variant"] = "secondary"
            clean_candidates.append(opt_payload)
            options.append(opt_payload)

        fields = {
            "topic_title": (core_entity or question or "Yer / Varlık Seçimi")[:120],
            "core_entity": str(core_entity or "").strip(),
            "original_question": str(question or "").strip(),
            "allow_web_search": bool(allow_web_search),
            "allow_archive_search": bool(allow_archive_search),
            "provider": provider or "",
            "model": model or "",
        }
        draft = self.catalog.create_official_document_draft(
            document_id=document_id,
            task_id=task_id,
            session_id=session_id,
            document_type="entity_disambiguation",
            status="collecting",
            user_request=question,
            fields=fields,
            provenance={"entity_choice": self._build_field_provenance("pending", "system")},
            options_context={"candidates": clean_candidates},
            citations=[],
            require_tc_kimlik=False,
            save_to_desktop=False,
        )
        q_row = self.catalog.create_official_document_question(
            question_id=question_id,
            document_id=document_id,
            task_id=task_id,
            session_id=session_id,
            field_id="entity_disambiguation_choice",
            field_label="Yer / Varlık Netleştirme",
            prompt_text=prompt_text,
            options=options,
            allow_free_text=True,
            free_text_placeholder="İlçe, şehir veya tam adı yazın…",
            is_sensitive=False,
        )
        return self._question_row_to_card_payload(q_row, draft)

    def create_validation_conflict_card(
        self,
        *,
        task_id: str,
        session_id: Optional[str],
        question: str,
        prompt_text: str,
        conflicts: Sequence[str],
        unsupported_numbers: Sequence[str] = (),
        evidence_excerpt: str = "",
        draft_answer_preview: str = "",
        citations: Sequence[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        """Arşiv çakışmasında taslağı gizlemek yerine kullanıcıya seçim sorusu sunan kartı oluşturur."""
        document_id = f"doc_{uuid.uuid4().hex[:12]}"
        question_id = f"q_{uuid.uuid4().hex[:10]}"
        fields = {
            "topic_title": (question or "Yanıt Doğrulama Tercihi")[:120],
            "conflicts": [str(c) for c in conflicts],
            "unsupported_numbers": [str(n) for n in unsupported_numbers],
            "evidence_excerpt": str(evidence_excerpt or "")[:1200],
            "draft_answer_preview": str(draft_answer_preview or "")[:1500],
        }
        options = [
            {
                "option_id": "keep_draft",
                "label": "Bu haliyle kalsın",
                "action": "select",
            },
            {
                "option_id": "use_archive",
                "label": "Arşiv belgesindeki değeri/hükmü kullan",
                "action": "select",
                "variant": "secondary",
            },
        ]
        draft = self.catalog.create_official_document_draft(
            document_id=document_id,
            task_id=task_id,
            session_id=session_id,
            document_type="validation_conflict",
            status="collecting",
            user_request=question,
            fields=fields,
            provenance={"validation_conflict": self._build_field_provenance("pending", "system")},
            options_context={"conflicts": fields["conflicts"]},
            citations=list(citations),
            require_tc_kimlik=False,
            save_to_desktop=False,
        )
        q_row = self.catalog.create_official_document_question(
            question_id=question_id,
            document_id=document_id,
            task_id=task_id,
            session_id=session_id,
            field_id="validation_conflict_choice",
            field_label="Kaynak / Değer Çakışması",
            prompt_text=prompt_text,
            options=options,
            allow_free_text=True,
            free_text_placeholder="Tercih ettiğiniz değeri veya açıklamayı yazın…",
            is_sensitive=False,
        )
        return self._question_row_to_card_payload(q_row, draft)

    def hydrate_interactive_cards(self, cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Kayıtlı sohbet mesajlarındaki soru kartlarını SQLite'taki güncel taslak/soru durumu ve kaynak üstverisiyle zenginleştirir."""
        out: list[dict[str, Any]] = []
        for card in cards or []:
            if not isinstance(card, dict):
                continue
            doc_id = str(card.get("document_id") or "").strip()
            q_id = str(card.get("question_id") or "").strip()
            if doc_id and q_id:
                try:
                    draft = self.catalog.get_official_document_draft(doc_id)
                    q_row = self.catalog.get_official_document_question(q_id)
                    if draft and q_row and q_row.get("document_id") == doc_id:
                        out.append(self._question_row_to_card_payload(q_row, draft))
                        continue
                except Exception:
                    pass
            out.append(card)
        return out

    def attach_question_message_id(self, question_id: str, message_id: int) -> None:
        self.catalog.update_official_document_question(question_id, message_id=int(message_id))

    def get_document_state(self, document_id: str) -> Optional[dict[str, Any]]:
        """Belge taslağının durumunu ve soru kartlarını döner."""
        draft = self.catalog.get_official_document_draft(document_id)
        if not draft:
            return None
        questions = self.catalog.list_official_document_questions(document_id)
        safe_fields: dict[str, Any] = {str(k): v for k, v in (draft.get("fields") or {}).items()}
        if safe_fields.get("tc_kimlik_no"):
            safe_fields["tc_kimlik_no"] = mask_tc_kimlik_no(str(safe_fields["tc_kimlik_no"]))
        return {
            "document_id": draft["document_id"],
            "task_id": draft["task_id"],
            "session_id": draft.get("session_id"),
            "document_type": draft["document_type"],
            "status": draft["status"],
            "fields": safe_fields,
            "provenance": self._safe_provenance_summary(draft["provenance"]),
            "require_tc_kimlik": bool(draft["require_tc_kimlik"]),
            "pdf_export": draft.get("pdf_export"),
            "questions": [self._question_row_to_card_payload(q, draft) for q in questions],
            "created_at": draft["created_at"],
            "updated_at": draft["updated_at"],
        }

    def _apply_general_pdf_parsed_prefs(
        self,
        *,
        parsed: dict[str, Any],
        fields: dict[str, Any],
        provenance: dict[str, Any],
        options_ctx: dict[str, Any],
    ) -> list[str]:
        """Serbest metinden yakalanan genel PDF tercihlerini alanlara ve provenance'a yazar."""
        labels: list[str] = []
        if "language" in parsed:
            lang_val = parsed["language"]
            fields["language"] = lang_val
            options_ctx["pending_manual_language"] = False
            lang_disp = "Türkçe" if lang_val == "tr" else ("İngilizce" if lang_val == "en" else str(lang_val))
            provenance["language"] = self._build_field_provenance(lang_val, "user_provided")
            labels.append(lang_disp)
        if "tone" in parsed:
            tone_val = parsed["tone"]
            fields["tone"] = tone_val
            tone_disp = "Resmî" if tone_val == "formal" else "Sade"
            provenance["tone"] = self._build_field_provenance(tone_val, "user_provided")
            labels.append(tone_disp)
        if "include_signature" in parsed and not bool(options_ctx.get("is_simple_list") or fields.get("is_simple_list")):
            sig_val = bool(parsed["include_signature"])
            fields["include_signature"] = sig_val
            sig_disp = "İmza ekle" if sig_val else "İmzasız"
            provenance["include_signature"] = self._build_field_provenance(
                "Ekle" if sig_val else "Ekleme", "user_provided"
            )
            labels.append(sig_disp)
        if "date_pref" in parsed:
            dp = parsed["date_pref"]
            fields["date_pref"] = dp
            options_ctx["pending_manual_date"] = False
            if dp == "custom" and parsed.get("custom_date"):
                fields["custom_date"] = str(parsed["custom_date"])
                provenance["date_pref"] = self._build_field_provenance(fields["custom_date"], "user_provided")
                labels.append(fields["custom_date"])
            else:
                dp_disp = {"today": "Bugün", "blank": "Gün ve ay boş", "none": "Tarihsiz"}.get(dp, str(dp))
                provenance["date_pref"] = self._build_field_provenance(dp, "user_provided")
                labels.append(dp_disp)
        return labels

    def answer_question(
        self,
        *,
        document_id: str,
        question_id: str,
        selected_option_id: Optional[str] = None,
        free_text: Optional[str] = None,
        action: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> dict[str, Any]:
        """Bir soru kartının yanıtını doğrular, kaydeder ve otomatik olarak sonraki adıma/PDF'ye geçer."""
        lock = self._get_doc_lock(document_id)
        with lock:
            draft = self.catalog.get_official_document_draft(document_id)
            if not draft:
                raise LookupError("Belge taslağı bulunamadı.")
            q_row = self.catalog.get_official_document_question(question_id)
            if not q_row or q_row["document_id"] != document_id:
                raise LookupError("Bu belgeye bağlı soru kartı bulunamadı.")

            # Çift tıklama / tekrar gönderim için idempotent yanıt
            if q_row["status"] == "answered":
                cached = dict(q_row.get("response_payload") or {})
                cached["valid"] = True
                cached["idempotent_replay"] = True
                cached["answered_card"] = self._question_row_to_card_payload(q_row, draft)
                if draft.get("pdf_export"):
                    cached.setdefault("pdf_export", draft["pdf_export"])
                return cached

            if draft.get("document_type") == "person_field_table":
                if self._person_field_table_handler is None:
                    raise RuntimeError("Kişi listesi alan doğrulama işleyicisi kayıtlı değil.")
                return self._person_field_table_handler(
                    document_id=document_id,
                    question_id=question_id,
                    draft=draft,
                    q_row=q_row,
                    selected_option_id=selected_option_id,
                    free_text=free_text,
                    action=action,
                    idempotency_key=idempotency_key,
                )

            if draft.get("document_type") == "entity_disambiguation":
                if self._entity_disambiguation_handler is None:
                    raise RuntimeError("Varlık netleştirme işleyicisi kayıtlı değil.")
                return self._entity_disambiguation_handler(
                    document_id=document_id,
                    question_id=question_id,
                    draft=draft,
                    q_row=q_row,
                    selected_option_id=selected_option_id,
                    free_text=free_text,
                    action=action,
                    idempotency_key=idempotency_key,
                )

            field_id = q_row["field_id"]
            eff_action = (action or "").strip().lower()
            opt_id = (selected_option_id or "").strip()
            raw_text = (free_text or "").strip()

            if opt_id == "leave_blank" or eff_action == "leave_blank":
                eff_action = "leave_blank"

            fields: dict[str, Any] = {str(k): v for k, v in (draft.get("fields") or {}).items()}
            provenance: dict[str, Any] = {str(k): v for k, v in (draft.get("provenance") or {}).items()}
            options_ctx: dict[str, Any] = {str(k): v for k, v in (draft.get("options_context") or {}).items()}
            require_tc = bool(draft["require_tc_kimlik"])
            display_answer = ""
            answered_source = "user_provided"

            # Alan bazlı doğrulama ve güncelleme
            if field_id == "tc_source_conflict":
                tc_sources: list[dict[str, Any]] = [
                    s for s in (options_ctx.get("archive_tc_sources") or []) if isinstance(s, dict)
                ]
                if eff_action == "leave_blank":
                    fields["tc_kimlik_no"] = ""
                    provenance["tc_kimlik_no"] = self._build_field_provenance("", "user_skipped", is_sensitive=True)
                    provenance["tc_source_conflict"] = self._build_field_provenance("Belgede boş bırakıldı", "user_skipped")
                    options_ctx["tc_conflict"] = False
                    options_ctx["tc_manual_requested"] = False
                    display_answer = "Belgede boş bırakıldı"
                    answered_source = "user_skipped"
                elif opt_id == "manual_tc" or eff_action == "manual_entry":
                    if raw_text:
                        ok, clean_tc, err_msg = validate_tc_kimlik_no(raw_text)
                        if not ok:
                            return {
                                "valid": False,
                                "error": err_msg,
                                "document_id": document_id,
                                "question_id": question_id,
                                "card": self._question_row_to_card_payload(q_row, draft),
                            }
                        fields["tc_kimlik_no"] = clean_tc
                        provenance["tc_kimlik_no"] = self._build_field_provenance(
                            clean_tc, "user_provided", is_sensitive=True
                        )
                        provenance["tc_source_conflict"] = self._build_field_provenance(
                            mask_tc_kimlik_no(clean_tc), "user_provided"
                        )
                        options_ctx["tc_conflict"] = False
                        options_ctx["tc_manual_requested"] = False
                        display_answer = mask_tc_kimlik_no(clean_tc)
                        answered_source = "user_provided"
                    else:
                        options_ctx["tc_conflict"] = False
                        options_ctx["tc_manual_requested"] = True
                        provenance["tc_source_conflict"] = self._build_field_provenance(
                            "Numarayı kendim gireceğim", "user_provided"
                        )
                        display_answer = "Numarayı kendim gireceğim"
                        answered_source = "user_provided"
                elif opt_id:
                    chosen_src = next((s for s in tc_sources if s.get("option_id") == opt_id), None)
                    if chosen_src is None:
                        return {
                            "valid": False,
                            "error": "Geçersiz kaynak seçeneği. Lütfen listelenen kaynaklardan birini seçin.",
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                    fields["tc_kimlik_no"] = chosen_src["tc_kimlik_no"]
                    provenance["tc_kimlik_no"] = self._build_field_provenance(
                        chosen_src["tc_kimlik_no"],
                        "archive",
                        doc_id=chosen_src.get("doc_id"),
                        version_id=chosen_src.get("version_id"),
                        version_number=chosen_src.get("version_number"),
                        modified_at=chosen_src.get("modified_at"),
                        file_name=chosen_src.get("file_name"),
                        page_number=chosen_src.get("page_number"),
                        sheet_name=chosen_src.get("sheet_name"),
                        row_index=chosen_src.get("row_index"),
                        is_sensitive=True,
                    )
                    provenance["tc_source_conflict"] = self._build_field_provenance(
                        chosen_src["label"],
                        "archive",
                        doc_id=chosen_src.get("doc_id"),
                        version_id=chosen_src.get("version_id"),
                        version_number=chosen_src.get("version_number"),
                        modified_at=chosen_src.get("modified_at"),
                        file_name=chosen_src.get("file_name"),
                        page_number=chosen_src.get("page_number"),
                        sheet_name=chosen_src.get("sheet_name"),
                        row_index=chosen_src.get("row_index"),
                    )
                    options_ctx["tc_conflict"] = False
                    options_ctx["tc_manual_requested"] = False
                    display_answer = chosen_src["label"]
                    answered_source = "archive"
                else:
                    if not raw_text:
                        return {
                            "valid": False,
                            "error": "Lütfen hangi kaynağı esas alacağınızı seçin veya kaynak adını açıkça yazın.",
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                    norm_ft = normalize_turkish(raw_text.lower().replace("’", "'"))
                    if re.search(r"\b(?:bos\s+birak|belgede\s+bos|tc\s+ekleme|ekleme|olmasin)\b", norm_ft):
                        fields["tc_kimlik_no"] = ""
                        provenance["tc_kimlik_no"] = self._build_field_provenance("", "user_skipped", is_sensitive=True)
                        provenance["tc_source_conflict"] = self._build_field_provenance("Belgede boş bırakıldı", "user_skipped")
                        options_ctx["tc_conflict"] = False
                        options_ctx["tc_manual_requested"] = False
                        display_answer = "Belgede boş bırakıldı"
                        answered_source = "user_skipped"
                    elif re.search(r"\b(?:kendim\s+girec|kendim\s+yazac|elle\s+girec|ben\s+girec)\b", norm_ft):
                        options_ctx["tc_conflict"] = False
                        options_ctx["tc_manual_requested"] = True
                        provenance["tc_source_conflict"] = self._build_field_provenance(
                            "Numarayı kendim gireceğim", "user_provided"
                        )
                        display_answer = "Numarayı kendim gireceğim"
                        answered_source = "user_provided"
                    else:
                        tc_in_free = re.search(r"(?<!\d)(\d{11})(?!\d)", raw_text)
                        if tc_in_free:
                            ok, clean_tc, err_msg = validate_tc_kimlik_no(tc_in_free.group(1))
                            if not ok:
                                return {
                                    "valid": False,
                                    "error": err_msg,
                                    "document_id": document_id,
                                    "question_id": question_id,
                                    "card": self._question_row_to_card_payload(q_row, draft),
                                }
                            matched_by_tc = next((s for s in tc_sources if s.get("tc_kimlik_no") == clean_tc), None)
                            fields["tc_kimlik_no"] = clean_tc
                            if matched_by_tc is not None:
                                provenance["tc_kimlik_no"] = self._build_field_provenance(
                                    clean_tc,
                                    "archive",
                                    doc_id=matched_by_tc.get("doc_id"),
                                    version_id=matched_by_tc.get("version_id"),
                                    version_number=matched_by_tc.get("version_number"),
                                    modified_at=matched_by_tc.get("modified_at"),
                                    file_name=matched_by_tc.get("file_name"),
                                    page_number=matched_by_tc.get("page_number"),
                                    sheet_name=matched_by_tc.get("sheet_name"),
                                    row_index=matched_by_tc.get("row_index"),
                                    is_sensitive=True,
                                )
                                display_answer = matched_by_tc["label"]
                                answered_source = "archive"
                            else:
                                provenance["tc_kimlik_no"] = self._build_field_provenance(
                                    clean_tc, "user_provided", is_sensitive=True
                                )
                                display_answer = mask_tc_kimlik_no(clean_tc)
                                answered_source = "user_provided"
                            provenance["tc_source_conflict"] = self._build_field_provenance(display_answer, answered_source)
                            options_ctx["tc_conflict"] = False
                            options_ctx["tc_manual_requested"] = False
                        else:
                            chosen_src = self._match_tc_source_free_text(raw_text, tc_sources)
                            if chosen_src is None:
                                return {
                                    "valid": False,
                                    "error": (
                                        "Serbest yanıtınız hangi kaynağın esas alınacağını açıkça belirtmiyor; çelişki çözülmedi. "
                                        "Lütfen yukarıdaki kaynaklardan birini seçin, belge adını veya son 4 hanesini yazın, "
                                        "geçerli 11 haneli numara girin ya da 'Belgede boş bırak' seçeneğini kullanın."
                                    ),
                                    "document_id": document_id,
                                    "question_id": question_id,
                                    "card": self._question_row_to_card_payload(q_row, draft),
                                }
                            fields["tc_kimlik_no"] = chosen_src["tc_kimlik_no"]
                            provenance["tc_kimlik_no"] = self._build_field_provenance(
                                chosen_src["tc_kimlik_no"],
                                "archive",
                                doc_id=chosen_src.get("doc_id"),
                                version_id=chosen_src.get("version_id"),
                                version_number=chosen_src.get("version_number"),
                                modified_at=chosen_src.get("modified_at"),
                                file_name=chosen_src.get("file_name"),
                                page_number=chosen_src.get("page_number"),
                                sheet_name=chosen_src.get("sheet_name"),
                                row_index=chosen_src.get("row_index"),
                                is_sensitive=True,
                            )
                            provenance["tc_source_conflict"] = self._build_field_provenance(
                                chosen_src["label"],
                                "archive",
                                doc_id=chosen_src.get("doc_id"),
                                version_id=chosen_src.get("version_id"),
                                version_number=chosen_src.get("version_number"),
                                modified_at=chosen_src.get("modified_at"),
                                file_name=chosen_src.get("file_name"),
                                page_number=chosen_src.get("page_number"),
                                sheet_name=chosen_src.get("sheet_name"),
                                row_index=chosen_src.get("row_index"),
                            )
                            options_ctx["tc_conflict"] = False
                            options_ctx["tc_manual_requested"] = False
                            display_answer = chosen_src["label"]
                            answered_source = "archive"

            elif field_id == "tc_kimlik_no":
                if eff_action == "leave_blank":
                    fields["tc_kimlik_no"] = ""
                    provenance["tc_kimlik_no"] = self._build_field_provenance("", "user_skipped", is_sensitive=True)
                    options_ctx["tc_manual_requested"] = False
                    display_answer = "Belgede boş bırakıldı"
                    answered_source = "user_skipped"
                else:
                    ok, clean_tc, err_msg = validate_tc_kimlik_no(raw_text)
                    if not ok:
                        return {
                            "valid": False,
                            "error": err_msg,
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                    fields["tc_kimlik_no"] = clean_tc
                    provenance["tc_kimlik_no"] = self._build_field_provenance(
                        clean_tc, "user_provided", is_sensitive=True
                    )
                    options_ctx["tc_manual_requested"] = False
                    options_ctx["tc_conflict"] = False
                    display_answer = mask_tc_kimlik_no(clean_tc)
                    answered_source = "user_provided"

            elif field_id == "issuing_company":
                if eff_action == "leave_blank":
                    fields["issuing_company"] = ""
                    provenance["issuing_company"] = self._build_field_provenance("", "user_skipped")
                    if not fields.get("signatory_name"):
                        provenance["signatory_name"] = self._build_field_provenance("", "user_skipped")
                    display_answer = "PDF'de boş bırakıldı"
                    answered_source = "user_skipped"
                else:
                    chosen_firm: Optional[dict[str, Any]] = None
                    cand_firms: list[dict[str, Any]] = [
                        cf for cf in (options_ctx.get("candidate_firms") or []) if isinstance(cf, dict)
                    ]
                    if opt_id:
                        chosen_firm = next((cf for cf in cand_firms if cf.get("option_id") == opt_id), None)
                    if chosen_firm is not None:
                        fields["issuing_company"] = chosen_firm["legal_name"]
                        provenance["issuing_company"] = self._build_field_provenance(
                            chosen_firm["legal_name"],
                            chosen_firm.get("source") or "org_profile",
                            profile_id=chosen_firm.get("profile_id"),
                            doc_id=chosen_firm.get("doc_id"),
                            version_id=chosen_firm.get("version_id"),
                            file_name=chosen_firm.get("file_name"),
                        )
                        if not fields.get("signatory_name") and chosen_firm.get("signatory_name"):
                            fields["signatory_name"] = chosen_firm["signatory_name"]
                            provenance["signatory_name"] = self._build_field_provenance(
                                chosen_firm["signatory_name"],
                                "org_profile",
                                profile_id=chosen_firm.get("profile_id"),
                            )
                        if not fields.get("signatory_title") and chosen_firm.get("signatory_title"):
                            fields["signatory_title"] = chosen_firm["signatory_title"]
                            provenance["signatory_title"] = self._build_field_provenance(
                                chosen_firm["signatory_title"],
                                "org_profile",
                                profile_id=chosen_firm.get("profile_id"),
                            )
                        if chosen_firm.get("require_tc_kimlik") and not fields.get("tc_suppressed"):
                            require_tc = True
                        display_answer = chosen_firm["legal_name"]
                        answered_source = chosen_firm.get("source") or "user_provided"
                    else:
                        if not raw_text:
                            return {
                                "valid": False,
                                "error": "Lütfen bir firma seçin, firma unvanını yazın veya 'PDF'de boş bırak' düğmesini kullanın.",
                                "document_id": document_id,
                                "question_id": question_id,
                                "card": self._question_row_to_card_payload(q_row, draft),
                            }
                        if is_forbidden_issuing_company(raw_text):
                            return {
                                "valid": False,
                                "error": "Asistan ürün adı düzenleyen kurum olarak kullanılamaz. Lütfen firmanın gerçek ticari unvanını yazın.",
                                "document_id": document_id,
                                "question_id": question_id,
                                "card": self._question_row_to_card_payload(q_row, draft),
                            }
                        company_text = raw_text
                        sig_in_line = re.search(r"[/|]\s*(?:yetkili\s*[:\-]?\s*)?(.+)$", raw_text, flags=re.IGNORECASE)
                        if sig_in_line:
                            company_text = raw_text[: sig_in_line.start()].strip()
                            sig_raw = sig_in_line.group(1).strip()
                            if "," in sig_raw:
                                sn, st = [x.strip() for x in sig_raw.split(",", 1)]
                                fields["signatory_name"] = sn
                                fields["signatory_title"] = st
                                provenance["signatory_name"] = self._build_field_provenance(sn, "user_provided")
                                provenance["signatory_title"] = self._build_field_provenance(st, "user_provided")
                            elif sig_raw:
                                fields["signatory_name"] = sig_raw
                                provenance["signatory_name"] = self._build_field_provenance(sig_raw, "user_provided")

                        fields["issuing_company"] = company_text
                        provenance["issuing_company"] = self._build_field_provenance(company_text, "user_provided")
                        for p in self.catalog.list_organization_profiles():
                            if normalize_turkish(p["legal_name"].lower()) == normalize_turkish(company_text.lower()):
                                if not fields.get("signatory_name") and p.get("signatory_name"):
                                    fields["signatory_name"] = p["signatory_name"]
                                    provenance["signatory_name"] = self._build_field_provenance(
                                        p["signatory_name"], "org_profile", profile_id=p["id"]
                                    )
                                if not fields.get("signatory_title") and p.get("signatory_title"):
                                    fields["signatory_title"] = p["signatory_title"]
                                    provenance["signatory_title"] = self._build_field_provenance(
                                        p["signatory_title"], "org_profile", profile_id=p["id"]
                                    )
                                if p.get("require_tc_kimlik") and not fields.get("tc_suppressed"):
                                    require_tc = True
                                break
                        display_answer = company_text
                        answered_source = "user_provided"
                options_ctx["firm_ambiguous"] = False
                # Seçilen kurum profili TC zorunluluğu getirdiyse ve çelişen arşiv TC kaynakları varsa çelişki kartını aç!
                if (
                    require_tc
                    and not fields.get("tc_kimlik_no")
                    and options_ctx.get("has_conflicting_tc_sources")
                    and not self._is_field_skipped(draft, "tc_kimlik_no")
                ):
                    options_ctx["tc_conflict"] = True

            elif field_id == "signatory_name":
                if eff_action == "leave_blank":
                    fields["signatory_name"] = ""
                    fields["signatory_title"] = ""
                    provenance["signatory_name"] = self._build_field_provenance("", "user_skipped")
                    display_answer = "PDF'de boş bırakıldı"
                    answered_source = "user_skipped"
                else:
                    if not raw_text:
                        return {
                            "valid": False,
                            "error": "Lütfen imza yetkilisinin adını yazın veya 'PDF'de boş bırak' seçeneğini kullanın.",
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                    if is_forbidden_issuing_company(raw_text):
                        return {
                            "valid": False,
                            "error": "Asistan adı imza yetkilisi olarak kullanılamaz.",
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                    if "," in raw_text or " - " in raw_text:
                        parts = [p.strip() for p in re.split(r",|\s+-\s+", raw_text, maxsplit=1) if p.strip()]
                        fields["signatory_name"] = parts[0]
                        fields["signatory_title"] = parts[1] if len(parts) > 1 else ""
                    else:
                        fields["signatory_name"] = raw_text
                    provenance["signatory_name"] = self._build_field_provenance(fields["signatory_name"], "user_provided")
                    if fields.get("signatory_title"):
                        provenance["signatory_title"] = self._build_field_provenance(
                            fields["signatory_title"], "user_provided"
                        )
                    display_answer = raw_text
                    answered_source = "user_provided"

            elif field_id == "assigned_person_choice":
                cand_persons: list[dict[str, Any]] = [
                    cp for cp in (options_ctx.get("candidate_persons") or []) if isinstance(cp, dict)
                ]
                chosen_p = next((cp for cp in cand_persons if cp.get("option_id") == opt_id), None) if opt_id else None
                if chosen_p is None and not raw_text:
                    return {
                        "valid": False,
                        "error": "Lütfen ilgili personel kaydını seçin veya ayırt edici bilgi yazın.",
                        "document_id": document_id,
                        "question_id": question_id,
                        "card": self._question_row_to_card_payload(q_row, draft),
                    }
                if chosen_p is None and raw_text:
                    norm_ft = normalize_turkish(raw_text.lower())
                    matched_p = [
                        cp
                        for cp in cand_persons
                        if any(
                            tok and tok in norm_ft
                            for tok in (
                                normalize_turkish(str(cp.get("company_name") or "").lower()),
                                normalize_turkish(str(cp.get("project_or_site") or "").lower()),
                                normalize_turkish(str(cp.get("file_name") or "").lower()),
                            )
                            if len(tok) >= 3
                        )
                    ]
                    if len(matched_p) == 1:
                        chosen_p = matched_p[0]
                    elif len(matched_p) != 1 and cand_persons:
                        return {
                            "valid": False,
                            "error": (
                                "Yanıtınız hangi personel kaydının seçildiğini açıkça belirtmiyor. "
                                "Lütfen listeden bir kaydı seçin veya ayırt edici proje/firma adını yazın."
                            ),
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                if chosen_p is not None:
                    fields["assigned_person"] = chosen_p["person_name"]
                    provenance["assigned_person"] = self._build_field_provenance(
                        chosen_p["person_name"],
                        "archive",
                        doc_id=chosen_p.get("doc_id"),
                        version_id=chosen_p.get("version_id"),
                        version_number=chosen_p.get("version_number"),
                        modified_at=chosen_p.get("modified_at"),
                        file_name=chosen_p.get("file_name"),
                        page_number=chosen_p.get("page_number"),
                        sheet_name=chosen_p.get("sheet_name"),
                        row_index=chosen_p.get("row_index"),
                    )
                    if require_tc and not fields.get("tc_kimlik_no") and chosen_p.get("tc_kimlik_no"):
                        fields["tc_kimlik_no"] = chosen_p["tc_kimlik_no"]
                        provenance["tc_kimlik_no"] = self._build_field_provenance(
                            chosen_p["tc_kimlik_no"],
                            "archive",
                            doc_id=chosen_p.get("doc_id"),
                            version_id=chosen_p.get("version_id"),
                            version_number=chosen_p.get("version_number"),
                            modified_at=chosen_p.get("modified_at"),
                            file_name=chosen_p.get("file_name"),
                            page_number=chosen_p.get("page_number"),
                            sheet_name=chosen_p.get("sheet_name"),
                            row_index=chosen_p.get("row_index"),
                            is_sensitive=True,
                        )
                    if not fields.get("issuing_company") and chosen_p.get("company_name") and not options_ctx.get("firm_ambiguous"):
                        fields["issuing_company"] = chosen_p["company_name"]
                        provenance["issuing_company"] = self._build_field_provenance(
                            chosen_p["company_name"],
                            "archive",
                            doc_id=chosen_p.get("doc_id"),
                            version_id=chosen_p.get("version_id"),
                            file_name=chosen_p.get("file_name"),
                        )
                    display_answer = chosen_p["label"]
                    answered_source = "archive"
                options_ctx["person_ambiguous"] = False
                provenance["assigned_person_choice"] = self._build_field_provenance(display_answer, answered_source)

            elif field_id == "assigned_person":
                if not raw_text:
                    return {
                        "valid": False,
                        "error": "Lütfen görevlendirilecek kişinin adını ve soyadını yazın.",
                        "document_id": document_id,
                        "question_id": question_id,
                        "card": self._question_row_to_card_payload(q_row, draft),
                    }
                fields["assigned_person"] = tr_title_phrase(raw_text)
                provenance["assigned_person"] = self._build_field_provenance(fields["assigned_person"], "user_provided")
                display_answer = fields["assigned_person"]
                answered_source = "user_provided"

            # ---------------- Genel PDF Tercih Kartları ----------------
            elif field_id == "pdf_language":
                if opt_id == "lang:tr":
                    fields["language"] = "tr"
                    provenance["language"] = self._build_field_provenance("tr", "user_provided")
                    display_answer = "Türkçe"
                elif opt_id == "lang:en":
                    fields["language"] = "en"
                    provenance["language"] = self._build_field_provenance("en", "user_provided")
                    display_answer = "İngilizce"
                elif opt_id == "lang:other" or eff_action == "manual_entry":
                    if raw_text:
                        parsed = _parse_preference_free_text(raw_text, current_field="pdf_language_custom")
                        if "language" not in parsed:
                            return {
                                "valid": False,
                                "error": "Lütfen geçerli bir dil adı yazın (örn. Almanca, Fransızca).",
                                "document_id": document_id,
                                "question_id": question_id,
                                "card": self._question_row_to_card_payload(q_row, draft),
                            }
                        lbls = self._apply_general_pdf_parsed_prefs(
                            parsed=parsed, fields=fields, provenance=provenance, options_ctx=options_ctx
                        )
                        display_answer = " · ".join(lbls)
                    else:
                        options_ctx["pending_manual_language"] = True
                        display_answer = "Diğer"
                else:
                    norm_ft = normalize_turkish(raw_text.lower())
                    if norm_ft in {"diger", "baska", "baska dil"}:
                        options_ctx["pending_manual_language"] = True
                        display_answer = "Diğer"
                    else:
                        parsed = _parse_preference_free_text(raw_text, current_field="pdf_language")
                        if "language" not in parsed:
                            return {
                                "valid": False,
                                "error": "Lütfen bir dil seçin veya yazın (Türkçe, İngilizce veya diğer bir dil).",
                                "document_id": document_id,
                                "question_id": question_id,
                                "card": self._question_row_to_card_payload(q_row, draft),
                            }
                        lbls = self._apply_general_pdf_parsed_prefs(
                            parsed=parsed, fields=fields, provenance=provenance, options_ctx=options_ctx
                        )
                        display_answer = " · ".join(lbls)

            elif field_id == "pdf_language_custom":
                parsed = _parse_preference_free_text(raw_text, current_field="pdf_language_custom")
                if "language" not in parsed:
                    return {
                        "valid": False,
                        "error": "Lütfen belgenin hazırlanacağı dili yazın (örn. Almanca, Fransızca).",
                        "document_id": document_id,
                        "question_id": question_id,
                        "card": self._question_row_to_card_payload(q_row, draft),
                    }
                lbls = self._apply_general_pdf_parsed_prefs(
                    parsed=parsed, fields=fields, provenance=provenance, options_ctx=options_ctx
                )
                display_answer = " · ".join(lbls)

            elif field_id == "pdf_tone":
                if opt_id == "tone:formal":
                    fields["tone"] = "formal"
                    provenance["tone"] = self._build_field_provenance("formal", "user_provided")
                    display_answer = "Resmî"
                elif opt_id == "tone:plain":
                    fields["tone"] = "plain"
                    provenance["tone"] = self._build_field_provenance("plain", "user_provided")
                    display_answer = "Sade"
                else:
                    parsed = _parse_preference_free_text(raw_text, current_field="pdf_tone")
                    if "tone" not in parsed:
                        return {
                            "valid": False,
                            "error": "Lütfen üslup olarak 'Resmî' veya 'Sade' seçin ya da yazın.",
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                    lbls = self._apply_general_pdf_parsed_prefs(
                        parsed=parsed, fields=fields, provenance=provenance, options_ctx=options_ctx
                    )
                    display_answer = " · ".join(lbls)

            elif field_id == "pdf_signature":
                if opt_id == "sig:yes":
                    fields["include_signature"] = True
                    provenance["include_signature"] = self._build_field_provenance("Ekle", "user_provided")
                    display_answer = "Ekle"
                elif opt_id == "sig:no":
                    fields["include_signature"] = False
                    provenance["include_signature"] = self._build_field_provenance("Ekleme", "user_provided")
                    display_answer = "Ekleme"
                else:
                    parsed = _parse_preference_free_text(raw_text, current_field="pdf_signature")
                    if "include_signature" not in parsed:
                        return {
                            "valid": False,
                            "error": "Lütfen imza tercihi olarak 'Ekle' veya 'Ekleme' seçin ya da yazın.",
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                    lbls = self._apply_general_pdf_parsed_prefs(
                        parsed=parsed, fields=fields, provenance=provenance, options_ctx=options_ctx
                    )
                    display_answer = " · ".join(lbls)

            elif field_id == "pdf_date":
                is_official_doc = draft.get("document_type") == "official_letter"
                ref_year = datetime.now().year
                if opt_id == "date:today":
                    fields["date_pref"] = "today"
                    provenance["date_pref"] = self._build_field_provenance("today", "user_provided")
                    if is_official_doc:
                        fields["document_date"] = datetime.now().strftime("%d/%m/%Y")
                        fields["date_suppressed"] = False
                        options_ctx["ask_official_date_pref"] = False
                        provenance["document_date"] = self._build_field_provenance(fields["document_date"], "user_provided")
                    display_answer = "Bugün"
                elif opt_id == "date:blank":
                    fields["date_pref"] = "blank"
                    provenance["date_pref"] = self._build_field_provenance("blank", "user_provided")
                    if is_official_doc:
                        fields["document_date"] = f"...../...../{ref_year}"
                        fields["date_suppressed"] = False
                        options_ctx["ask_official_date_pref"] = False
                        provenance["document_date"] = self._build_field_provenance(fields["document_date"], "user_provided")
                    display_answer = "Gün ve ay boş"
                elif opt_id == "date:none":
                    fields["date_pref"] = "none"
                    provenance["date_pref"] = self._build_field_provenance("none", "user_provided")
                    if is_official_doc:
                        fields["document_date"] = ""
                        fields["date_suppressed"] = True
                        options_ctx["ask_official_date_pref"] = False
                        provenance["document_date"] = self._build_field_provenance("", "suppressed")
                    display_answer = "Tarihsiz"
                elif opt_id == "date:custom" or eff_action == "manual_entry":
                    if raw_text:
                        valid_d = sanitize_and_validate_date_value(raw_text)
                        if not valid_d:
                            return {
                                "valid": False,
                                "error": "Lütfen geçerli bir tarih yazın (örn. 15.06.2026).",
                                "document_id": document_id,
                                "question_id": question_id,
                                "card": self._question_row_to_card_payload(q_row, draft),
                            }
                        fields["date_pref"] = "custom"
                        fields["custom_date"] = valid_d
                        options_ctx["pending_manual_date"] = False
                        provenance["date_pref"] = self._build_field_provenance(valid_d, "user_provided")
                        if is_official_doc:
                            fields["document_date"] = valid_d
                            fields["date_suppressed"] = False
                            options_ctx["ask_official_date_pref"] = False
                            provenance["document_date"] = self._build_field_provenance(valid_d, "user_provided")
                        display_answer = valid_d
                    else:
                        options_ctx["pending_manual_date"] = True
                        display_answer = "Kendim yazacağım"
                else:
                    norm_ft = normalize_turkish(raw_text.lower())
                    if re.search(r"\b(?:kendim\s+yazac|kendim\s+girec|elle\s+yazac)\b", norm_ft):
                        options_ctx["pending_manual_date"] = True
                        display_answer = "Kendim yazacağım"
                    else:
                        parsed = _parse_preference_free_text(raw_text, current_field="pdf_date")
                        if "date_pref" not in parsed:
                            return {
                                "valid": False,
                                "error": "Lütfen tarih tercihi seçin (Bugün, Gün ve ay boş, Tarihsiz) veya geçerli bir tarih (örn. 15.06.2026) yazın.",
                                "document_id": document_id,
                                "question_id": question_id,
                                "card": self._question_row_to_card_payload(q_row, draft),
                            }
                        lbls = self._apply_general_pdf_parsed_prefs(
                            parsed=parsed, fields=fields, provenance=provenance, options_ctx=options_ctx
                        )
                        if is_official_doc:
                            dp = fields.get("date_pref")
                            if dp == "none":
                                fields["document_date"] = ""
                                fields["date_suppressed"] = True
                                provenance["document_date"] = self._build_field_provenance("", "suppressed")
                            elif dp == "today":
                                fields["document_date"] = datetime.now().strftime("%d/%m/%Y")
                                fields["date_suppressed"] = False
                                provenance["document_date"] = self._build_field_provenance(fields["document_date"], "user_provided")
                            elif dp == "blank":
                                fields["document_date"] = f"...../...../{ref_year}"
                                fields["date_suppressed"] = False
                                provenance["document_date"] = self._build_field_provenance(fields["document_date"], "user_provided")
                            elif dp == "custom" and fields.get("custom_date"):
                                fields["document_date"] = fields["custom_date"]
                                fields["date_suppressed"] = False
                                provenance["document_date"] = self._build_field_provenance(fields["document_date"], "user_provided")
                            options_ctx["ask_official_date_pref"] = False
                        display_answer = " · ".join(lbls)

            elif field_id == "pdf_date_custom":
                is_official_doc = draft.get("document_type") == "official_letter"
                if opt_id == "date:none":
                    fields["date_pref"] = "none"
                    options_ctx["pending_manual_date"] = False
                    provenance["date_pref"] = self._build_field_provenance("none", "user_provided")
                    if is_official_doc:
                        fields["document_date"] = ""
                        fields["date_suppressed"] = True
                        options_ctx["ask_official_date_pref"] = False
                        provenance["document_date"] = self._build_field_provenance("", "suppressed")
                    display_answer = "Tarihsiz"
                else:
                    parsed = _parse_preference_free_text(raw_text, current_field="pdf_date_custom")
                    if "date_pref" not in parsed:
                        return {
                            "valid": False,
                            "error": "Lütfen GG.AA.YYYY biçiminde geçerli bir tarih yazın (örn. 15.06.2026) veya 'Tarihsiz' seçeneğini kullanın.",
                            "document_id": document_id,
                            "question_id": question_id,
                            "card": self._question_row_to_card_payload(q_row, draft),
                        }
                    lbls = self._apply_general_pdf_parsed_prefs(
                        parsed=parsed, fields=fields, provenance=provenance, options_ctx=options_ctx
                    )
                    if is_official_doc:
                        dp = fields.get("date_pref")
                        if dp == "none":
                            fields["document_date"] = ""
                            fields["date_suppressed"] = True
                            provenance["document_date"] = self._build_field_provenance("", "suppressed")
                        elif dp == "custom" and fields.get("custom_date"):
                            fields["document_date"] = fields["custom_date"]
                            fields["date_suppressed"] = False
                            provenance["document_date"] = self._build_field_provenance(fields["document_date"], "user_provided")
                        options_ctx["ask_official_date_pref"] = False
                    display_answer = " · ".join(lbls)

            elif field_id == "pdf_content":
                if eff_action == "leave_blank" or opt_id == "leave_blank" or is_explicit_blank_template_request(raw_text):
                    fields["is_blank_template"] = True
                    provenance["pdf_content"] = self._build_field_provenance("", "user_skipped")
                    display_answer = "Boş şablon"
                    answered_source = "user_skipped"
                elif raw_text:
                    parsed_items = extract_user_supplied_items(raw_text)
                    if parsed_items:
                        fields["user_items"] = parsed_items
                        provenance["user_items"] = self._build_field_provenance(raw_text, "user_provided")
                    else:
                        fields["user_body_content"] = raw_text
                        provenance["user_body_content"] = self._build_field_provenance(raw_text, "user_provided")
                    provenance["pdf_content"] = self._build_field_provenance(raw_text, "user_provided")
                    display_answer = raw_text
                    answered_source = "user_provided"
                else:
                    return {
                        "valid": False,
                        "error": "Lütfen listede yer alacak kalemleri yazın veya 'Boş şablon olarak üret' seçeneğini kullanın.",
                        "document_id": document_id,
                        "question_id": question_id,
                        "card": self._question_row_to_card_payload(q_row, draft),
                    }

            elif field_id == "bulk_scope":
                if opt_id == "scope:all_isg_records":
                    fields["inclusion_criterion"] = "all_isg_records"
                    display_answer = "Tüm İSG personel kayıtları"
                    answered_source = "user_provided"
                elif opt_id == "scope:training_completed":
                    fields["inclusion_criterion"] = "training_completed"
                    display_answer = "Yalnız eğitim katılımı belgelenenler"
                    answered_source = "user_provided"
                elif raw_text:
                    norm_sc = normalize_turkish(raw_text.lower())
                    if any(k in norm_sc for k in ("egitim", "tamamla", "imzali", "sertifika")):
                        fields["inclusion_criterion"] = "training_completed"
                    elif any(k in norm_sc for k in ("tum", "butun", "personel", "katilimci")):
                        fields["inclusion_criterion"] = "all_isg_records"
                    else:
                        fields["inclusion_criterion"] = raw_text
                    display_answer = raw_text
                    answered_source = "user_provided"
                else:
                    return {
                        "valid": False,
                        "error": "Lütfen bir kapsam ölçütü seçin veya kendi ölçütünüzü yazın.",
                        "document_id": document_id,
                        "question_id": question_id,
                        "card": self._question_row_to_card_payload(q_row, draft),
                    }
                provenance["bulk_scope"] = self._build_field_provenance(display_answer, answered_source)

            elif field_id == "validation_conflict_choice":
                if opt_id == "keep_draft":
                    fields["conflict_resolution"] = "keep_draft"
                    display_answer = "Taslak değerleriyle kalsın"
                    answered_source = "user_provided"
                elif opt_id == "use_archive":
                    fields["conflict_resolution"] = "use_archive"
                    display_answer = "Arşiv belgesindeki değer/hüküm esas alınsın"
                    answered_source = "user_provided"
                elif raw_text:
                    fields["conflict_resolution"] = raw_text
                    display_answer = raw_text
                    answered_source = "user_provided"
                else:
                    return {
                        "valid": False,
                        "error": "Lütfen bir seçenek belirleyin veya tercih ettiğiniz değeri yazın.",
                        "document_id": document_id,
                        "question_id": question_id,
                        "card": self._question_row_to_card_payload(q_row, draft),
                    }
                provenance["validation_conflict"] = self._build_field_provenance(display_answer, answered_source)

            else:
                if eff_action == "leave_blank":
                    fields[field_id] = ""
                    provenance[field_id] = self._build_field_provenance("", "user_skipped")
                    display_answer = "PDF'de boş bırakıldı"
                    answered_source = "user_skipped"
                elif raw_text:
                    fields[field_id] = raw_text
                    provenance[field_id] = self._build_field_provenance(raw_text, "user_provided")
                    display_answer = raw_text
                    answered_source = "user_provided"
                else:
                    return {
                        "valid": False,
                        "error": "Lütfen geçerli bir yanıt girin.",
                        "document_id": document_id,
                        "question_id": question_id,
                        "card": self._question_row_to_card_payload(q_row, draft),
                    }


            # Taslağı güncelle
            updated_draft = self.catalog.update_official_document_draft(
                document_id,
                fields=fields,
                provenance=provenance,
                options_context=options_ctx,
                require_tc_kimlik=require_tc,
            ) or draft

            answered_at = datetime.now(timezone.utc).isoformat()
            updated_q = self.catalog.update_official_document_question(
                question_id,
                status="answered",
                display_answer=display_answer,
                answered_source=answered_source,
                idempotency_key=idempotency_key,
                answered_at=answered_at,
            ) or q_row
            answered_card = self._question_row_to_card_payload(updated_q, updated_draft)

            # Eski sohbet mesajındaki kartı kalıcı olarak "answered" hale getir
            if updated_q.get("message_id"):
                self.catalog.update_chat_message_cards(
                    int(updated_q["message_id"]),
                    [answered_card],
                    status="completed",
                )

            if updated_draft.get("document_type") == "validation_conflict":
                self.catalog.update_official_document_draft(document_id, status="completed")
                pref_msg = (
                    f"Tercihiniz kaydedildi: **{display_answer}**.\n\n"
                    + (
                        f"Esas alınacak arşiv kesiti:\n> {fields['evidence_excerpt'][:600]}"
                        if fields.get("conflict_resolution") == "use_archive" and fields.get("evidence_excerpt")
                        else "Mevcut taslak ve varsa üretilen dosyalar bu tercihinizle geçerli kabul edildi."
                    )
                )
                citations_conf = list(updated_draft.get("citations") or [])
                contract_conf = finalize_contract_fields(
                    mode="assistant",
                    knowledge_type="archive" if citations_conf else "general",
                    answer_text=pref_msg,
                    citations=citations_conf,
                    catalog=self.catalog,
                    abstained=False,
                    verified=True,
                    extra_coverage={
                        "provider_used": "validation_conflict_resolution",
                        "document_id": document_id,
                        "task_id": updated_draft["task_id"],
                    },
                )
                final_msg_rec: Optional[dict[str, Any]] = None
                if updated_draft.get("session_id"):
                    final_msg_rec = self.catalog.append_chat_message(
                        session_id=str(updated_draft["session_id"]),
                        role="assistant",
                        content=pref_msg,
                        mode="assistant",
                        meta="Çakışma Tercihi Kaydedildi",
                        provider_used="validation_conflict_resolution",
                        citations=contract_conf["citations"],
                        status="completed",
                        coverage=contract_conf["coverage"],
                        warnings=contract_conf["warnings"],
                    )
                completion_payload = {
                    "question": str(updated_draft.get("user_request") or ""),
                    "answer_text": pref_msg,
                    "provider_used": "validation_conflict_resolution",
                    "citations": contract_conf["citations"],
                    "status": "completed",
                    "coverage": contract_conf["coverage"],
                    "warnings": contract_conf["warnings"],
                    "file_exports": [],
                    "pdf_export": None,
                    "task_id": updated_draft["task_id"],
                }
                response_payload = {
                    "valid": True,
                    "completed": True,
                    "idempotent_replay": False,
                    "document_id": document_id,
                    "task_id": updated_draft["task_id"],
                    "session_id": updated_draft.get("session_id"),
                    "answered_card": answered_card,
                    "next_card": None,
                    "final_message": final_msg_rec,
                    "payload": completion_payload,
                    "file_exports": [],
                    "pdf_export": None,
                    "provenance": self._safe_provenance_summary(updated_draft["provenance"]),
                }
                self.catalog.update_official_document_question(
                    question_id,
                    response_payload=response_payload,
                )
                return response_payload

            if updated_draft.get("document_type") == "bulk_research":
                if self._bulk_research_handler is None:
                    raise RuntimeError("Toplu araştırma işleyicisi kayıtlı değil.")
                bulk_task_id = str(
                    fields.get("bulk_task_id")
                    or options_ctx.get("bulk_task_id")
                    or updated_draft["task_id"]
                )
                completion = self._bulk_research_handler(
                    task_id=bulk_task_id,
                    explicit_criterion=fields.get("inclusion_criterion"),
                    save_to_desktop=bool(fields.get("save_to_desktop")),
                )
                self.catalog.update_official_document_draft(document_id, status="completed")
                final_msg_record: Optional[dict[str, Any]] = None
                if updated_draft.get("session_id"):
                    final_msg_record = self.catalog.append_chat_message(
                        session_id=str(updated_draft["session_id"]),
                        role="assistant",
                        content=str(completion.get("answer_text") or ""),
                        mode="assistant",
                        meta="Kanıtlı Toplu Araştırma",
                        provider_used="bulk_research_pipeline",
                        citations=completion.get("citations") or [],
                        status=str(completion.get("status") or "completed"),
                        coverage=completion.get("coverage") or {},
                        warnings=completion.get("warnings") or [],
                        file_exports=completion.get("file_exports") or [],
                    )
                response_payload = {
                    "valid": True,
                    "completed": True,
                    "idempotent_replay": False,
                    "document_id": document_id,
                    "task_id": bulk_task_id,
                    "session_id": updated_draft.get("session_id"),
                    "answered_card": answered_card,
                    "next_card": None,
                    "final_message": final_msg_record,
                    "payload": completion,
                    "file_exports": completion.get("file_exports") or [],
                    "pdf_export": None,
                    "provenance": self._safe_provenance_summary(updated_draft["provenance"]),
                }
                self.catalog.update_official_document_question(
                    question_id,
                    response_payload=response_payload,
                )
                return response_payload

            is_general_pdf = updated_draft.get("document_type") == "general_pdf"
            workflow_provider = "general_pdf_workflow" if is_general_pdf else "official_document_workflow"
            workflow_meta = (
                "Belge Hazırlama Asistanı · Tercih Bekleniyor"
                if is_general_pdf
                else "Resmî Belge Asistanı · Ek Bilgi Bekleniyor"
            )
            workflow_mode = "general_pdf:clarification" if is_general_pdf else "official_document:clarification"

            # Başka eksik zorunlu alan / tercih kaldı mı?
            next_spec = self._determine_next_question_spec(updated_draft)
            if next_spec is not None:
                next_q = self.catalog.create_official_document_question(
                    question_id=f"q_{uuid.uuid4().hex[:10]}",
                    document_id=document_id,
                    task_id=updated_draft["task_id"],
                    session_id=updated_draft.get("session_id"),
                    field_id=next_spec["field_id"],
                    prompt_text=next_spec["prompt_text"],
                    field_label=next_spec["field_label"],
                    options=next_spec["options"],
                    allow_free_text=True,
                    free_text_placeholder=next_spec["free_text_placeholder"],
                    is_sensitive=next_spec["is_sensitive"],
                )
                next_card = self._question_row_to_card_payload(next_q, updated_draft)
                next_msg_record: Optional[dict[str, Any]] = None
                if updated_draft.get("session_id"):
                    next_msg_record = self.catalog.append_chat_message(
                        session_id=str(updated_draft["session_id"]),
                        role="assistant",
                        content=next_spec["chat_message"],
                        mode="assistant",
                        meta=workflow_meta,
                        provider_used=workflow_provider,
                        citations=updated_draft.get("citations") or [],
                        status="needs_clarification",
                        coverage={
                            "mode": workflow_mode,
                            "knowledge_type": "archive" if updated_draft.get("citations") else "general",
                            "provider_used": workflow_provider,
                            "document_id": document_id,
                            "task_id": updated_draft["task_id"],
                            "field_provenance": self._safe_provenance_summary(updated_draft["provenance"]),
                        },
                        warnings=[next_spec["warning_summary"]],
                        interactive_cards=[next_card],
                    )
                    self.catalog.update_official_document_question(
                        next_q["question_id"],
                        message_id=int(next_msg_record["id"]),
                    )
                response_payload = {
                    "valid": True,
                    "completed": False,
                    "idempotent_replay": False,
                    "document_id": document_id,
                    "task_id": updated_draft["task_id"],
                    "session_id": updated_draft.get("session_id"),
                    "answered_card": answered_card,
                    "next_card": next_card,
                    "next_message": next_msg_record,
                    "pdf_export": None,
                    "provenance": self._safe_provenance_summary(updated_draft["provenance"]),
                }
                self.catalog.update_official_document_question(
                    question_id,
                    response_payload=response_payload,
                )
                return response_payload

            # Zorunlu alan / tercih kalmadı -> PDF'yi otomatik olarak TEK SEFERDE üret!
            if is_general_pdf:
                completion = self._complete_general_pdf_draft(
                    draft=updated_draft,
                    append_chat_message=True,
                )
            else:
                completion = self._complete_draft_and_generate_pdf(
                    draft=updated_draft,
                    missing_fields_note=self._describe_missing_fields(updated_draft),
                    append_chat_message=True,
                )
            response_payload = {
                "valid": True,
                "completed": True,
                "idempotent_replay": False,
                "document_id": document_id,
                "task_id": updated_draft["task_id"],
                "session_id": updated_draft.get("session_id"),
                "session_title": completion.get("session_title"),
                "answered_card": answered_card,
                "next_card": None,
                "final_message": completion.get("chat_message"),
                "payload": completion,
                "pdf_export": completion.get("pdf_export"),
                "provenance": self._safe_provenance_summary(updated_draft["provenance"]),
            }
            self.catalog.update_official_document_question(
                question_id,
                response_payload=response_payload,
            )
            return response_payload

    def _default_build_general_pdf(
        self,
        draft: dict[str, Any],
        *,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Kullanıcının ilk isteğini, önceki sohbet metnini, seçilen/eşleşen arşiv kaynağını ve kart cevaplarını
        birleştiren dinamik belge üreticisi. Sabit 'Malzeme 1 / Belirtilecek' gibi yer tutucular kullanmaz."""
        fields = dict(draft.get("fields") or {})
        user_request = str(draft.get("user_request") or "").strip()
        language = str(fields.get("language") or "tr").strip()
        tone = str(fields.get("tone") or "plain").strip()
        is_simple_list = bool(fields.get("is_simple_list"))
        is_blank_template = bool(fields.get("is_blank_template"))
        include_sig = fields.get("include_signature")
        if is_simple_list and include_sig is None:
            include_sig = False
        date_pref = str(fields.get("date_pref") or "none").strip()
        custom_date = str(fields.get("custom_date") or "").strip()
        ref_now = now or datetime.now()

        prior_content = str(fields.get("prior_content") or "").strip()
        user_items: list[dict[str, str]] = list(fields.get("user_items") or [])
        if not user_items:
            user_items = extract_user_supplied_items(user_request)
            if not user_items and prior_content:
                user_items = extract_user_supplied_items(prior_content)
        user_body_content = str(fields.get("user_body_content") or "").strip()
        if not user_body_content:
            user_body_content = extract_user_supplied_body_content(user_request, prior_content=prior_content)

        archive_markdown = str(fields.get("archive_markdown") or "").strip()
        if not archive_markdown:
            archive_synth = self._synthesize_archive_backed_content(user_request)
            archive_markdown = str(archive_synth.get("markdown") or "").strip()

        suppress_date = date_pref == "none"
        explicit_doc_date: Optional[str] = None
        if date_pref == "today":
            explicit_doc_date = ref_now.strftime("%d/%m/%Y")
        elif date_pref == "blank":
            explicit_doc_date = f"...../...../{ref_now.year}"
        elif date_pref == "custom" and custom_date:
            explicit_doc_date = custom_date

        is_en = language.lower() in {"en", "english", "ingilizce"}
        is_formal = tone == "formal"
        # Tablo, sipariş kalemi veya çok bölümlü arşiv karşılaştırması içeren belgelerde
        # PdfExportService'in official_letter modunun tabloları kırpmasını önlemek için
        # layout_mode olarak "plain" kullanılır; resmî üslup ise metin/başlık/hitap/imza düzeyinde uygulanır.
        has_structured_blocks = bool(is_simple_list or user_items or archive_markdown or "|" in user_body_content)
        layout_mode = "official_letter" if (is_formal and not has_structured_blocks) else "plain"
        doc_type = "official_letter" if (is_formal and not has_structured_blocks) else "plain"

        raw_title = str(fields.get("topic_title") or "").strip() or derive_clean_pdf_title("", user_request=user_request)
        norm_req_for_title = normalize_turkish(user_request.lower())
        if archive_markdown and any(tok in norm_req_for_title for tok in ("karsilastir", "fark", "kiyas")):
            if any(tok in norm_req_for_title for tok in ("teslim", "sure")):
                raw_title = "Delivery Duration Comparison Report" if is_en else "Teslim Süresi Karşılaştırma Raporu"
            else:
                raw_title = "Document Comparison Report" if is_en else "Belge Karşılaştırma Raporu"
        if is_en:
            title = "INFORMATION NOTICE" if is_formal else "Document Summary"
            norm_req = norm_req_for_title
            if "siparis" in norm_req or "malzeme" in norm_req or "list" in norm_req or user_items:
                title = "ORDER LIST" if is_formal else "Order List"
            elif "musteri" in norm_req and "bilgilendirme" in norm_req:
                title = "CUSTOMER INFORMATION NOTICE" if is_formal else "Customer Information Note"
            elif "duyuru" in norm_req:
                title = "OFFICIAL ANNOUNCEMENT" if is_formal else "Announcement"
            elif "teklif" in norm_req:
                title = "PROPOSAL LETTER" if is_formal else "Proposal Note"
            elif raw_title and all(ord(ch) < 128 for ch in raw_title):
                title = raw_title.upper() if is_formal else raw_title
        else:
            title = raw_title.upper() if is_formal else raw_title

        lines: list[str] = []
        if not suppress_date and explicit_doc_date:
            lines.append(f"{'Date' if is_en else 'Tarih'}: {explicit_doc_date}")
            lines.append("")

        # 1. Arşiv belgelerine dayalı karşılaştırma / analiz / kaynak sayfalı içerik
        if archive_markdown:
            lines.append(f"# {title}")
            lines.append("")
            if is_formal:
                lines.append(f"**{'Subject' if is_en else 'Konu'}:** {raw_title}")
                lines.append("")
            lines.append(archive_markdown)
        # 2. Kullanıcının verdiği sipariş/malzeme kalemleri ("3 çuval pirinç", "8 kutu eldiven" vb.)
        elif user_items:
            lines.append(f"# {title}")
            lines.append("")
            if is_formal:
                lines.append(f"**{'Subject' if is_en else 'Konu'}:** {raw_title}")
                lines.append("")
                if is_en:
                    lines.append("Please find below the requested items and quantities prepared in formal order format:")
                else:
                    lines.append("Talep edilen kalem ve miktarlar aşağıda resmî sipariş ve tedarik düzeninde sunulmuştur:")
                lines.append("")
            for it in user_items:
                qty_val = str(it.get("quantity") or "").strip()
                item_val = str(it.get("item") or "").strip()
                raw_phrase = f"{qty_val} {item_val}".strip()
                lines.append(f"- {raw_phrase}")
            lines.append("")
            if is_en:
                lines.append("| Item | Quantity |")
                lines.append("| --- | --- |")
            else:
                lines.append("| Kalem | Miktar |")
                lines.append("| --- | --- |")
            for it in user_items:
                qty_val = str(it.get("quantity") or "").strip()
                item_val = str(it.get("item") or "").strip()
                lines.append(f"| {tr_title_phrase(item_val)} | {qty_val} |")
            if is_formal:
                lines.append("")
                lines.append(
                    "Kindly proceed with the necessary procurement and delivery actions."
                    if is_en
                    else "Yukarıda belirtilen kalemlerin tedarik edilerek tesliminin sağlanmasını rica ederiz."
                )
        # 3. Kullanıcı açıkça boş form / boş şablon istediyse
        elif is_blank_template:
            lines.append(f"# {title}")
            lines.append("")
            if is_en:
                lines.append("| Item / Field | Value / Quantity |")
                lines.append("| --- | --- |")
                lines.append("| .................... | .................... |")
                lines.append("| .................... | .................... |")
            else:
                lines.append("| Alan / Kalem | Bilgi / Miktar |")
                lines.append("| --- | --- |")
                lines.append("| .................... | .................... |")
                lines.append("| .................... | .................... |")
        # 4. Kullanıcının verdiği özel metin, paragraf veya önceki sohbet içeriği varsa
        elif user_body_content and normalize_turkish(user_body_content.lower()) != normalize_turkish(raw_title.lower()):
            if layout_mode == "official_letter":
                lines.append(f"{'Subject' if is_en else 'Konu'}: {title.title() if is_en else raw_title}")
                lines.append("")
                lines.append("Dear Valued Recipient," if is_en else "Sayın İlgili,")
                lines.append("")
                lines.append(user_body_content)
                lines.append("")
                lines.append(
                    "All relevant details are presented for your information and action."
                    if is_en
                    else "Gereğini bilgilerinize sunarız."
                )
            else:
                lines.append(f"# {title}")
                lines.append("")
                if is_formal:
                    lines.append(f"**{'Subject' if is_en else 'Konu'}:** {raw_title}")
                    lines.append("")
                lines.append(user_body_content)
        # 5. Sade liste / konu başlığı verilmiş liste (sabit 'Malzeme 1 / Belirtilecek' OLMADAN)
        elif is_simple_list:
            lines.append(f"# {title}")
            lines.append("")
            if is_en:
                lines.append(f"Requested scope: **{raw_title}**")
            else:
                lines.append(f"Talep konusu: **{raw_title}**")
            if user_body_content:
                lines.append("")
                lines.append(user_body_content)
        # 6. Genel resmî veya sade belge (kullanıcı yalnızca konu başlığı verdiyse)
        elif is_en:
            if is_formal:
                lines.extend(
                    [
                        f"Subject: {title.title()}",
                        "",
                        "Dear Valued Recipient,",
                        "",
                        f"This official notice has been prepared in accordance with your request regarding {raw_title}.",
                        "",
                        "All relevant project and operational details may be reviewed and finalized prior to distribution.",
                    ]
                )
            else:
                lines.extend(
                    [
                        f"# {title}",
                        "",
                        f"This plain document has been prepared to present the requested information regarding {raw_title} clearly and concisely.",
                    ]
                )
        else:
            if is_formal:
                lines.extend(
                    [
                        f"Konu: {raw_title}",
                        "",
                        "Sayın İlgili,",
                        "",
                        f"Talebiniz doğrultusunda {raw_title.lower()} kapsamında ilgili tarafların bilgilendirilmesi amacıyla işbu resmî yazı düzenlenmiştir.",
                        "",
                        "Gereğini bilgilerinize sunarız.",
                    ]
                )
            else:
                lines.extend(
                    [
                        f"# {title}",
                        "",
                        f"{raw_title} kapsamında talep edilen bilgiler sade ve anlaşılır biçimde aşağıda sunulmuştur.",
                    ]
                )

        if fields.get("start_date"):
            lines.append("")
            lines.append(
                f"Start Date: {fields['start_date']}" if is_en else f"Başlama Tarihi: {fields['start_date']}"
            )
        if fields.get("delivery_date"):
            lines.append("")
            lines.append(
                f"Delivery Date: {fields['delivery_date']}" if is_en else f"Teslim Tarihi: {fields['delivery_date']}"
            )

        markdown_text = "\n".join(lines).strip()
        pdf_res = self.pdf_export.export_markdown_to_pdf(
            title=title,
            markdown_text=markdown_text,
            save_to_desktop=bool(draft.get("save_to_desktop")),
            status="completed",
            layout_mode=layout_mode,
            document_type=doc_type,
            file_name=title,
            user_request=user_request,
            official_letter_date=None if suppress_date else explicit_doc_date,
            document_language=language,
            include_signature=bool(include_sig) if include_sig is not None else False,
            suppress_document_date=suppress_date,
            now=ref_now,
        )
        return {
            "pdf_export": pdf_res,
            "title": title,
            "markdown_text": markdown_text,
        }

    def _trigger_session_title_refresh(
        self,
        draft: dict[str, Any],
        *,
        visible_title: str,
        document_type: str,
    ) -> Optional[str]:
        """Görev tamamlandığında sohbet başlığını PDF teslimini bekletmeden günceller."""
        sid = str(draft.get("session_id") or "").strip()
        if not sid:
            return None
        safe_fields = dict(draft.get("fields") or {})
        safe_fields.pop("tc_kimlik_no", None)
        if self._chat_title_service is not None:
            try:
                return self._chat_title_service.schedule_session_title_refresh(
                    sid,
                    initial_request=str(draft.get("user_request") or ""),
                    output_title=visible_title,
                    output_summary=visible_title,
                    document_fields=safe_fields,
                    document_type=document_type,
                    run_async=True,
                )
            except Exception:
                return None
        try:
            from services.chat_title_service import build_fallback_title
            fb = build_fallback_title(
                initial_request=str(draft.get("user_request") or ""),
                output_title=visible_title,
                document_fields=safe_fields,
                document_type=document_type,
            )
            updated_sess = self.catalog.update_auto_chat_title(sid, fb, title_source="auto_fallback")
            return str((updated_sess or {}).get("title") or fb)
        except Exception:
            return None

    def _complete_general_pdf_draft(
        self,
        *,
        draft: dict[str, Any],
        append_chat_message: bool,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Onaylanan tercihlerle tek bir nihai genel PDF üretir, dosyadan doğrular ve sohbete kaydeder."""
        if self._general_pdf_builder is not None:
            built = self._general_pdf_builder(draft)
        else:
            built = self._default_build_general_pdf(draft, now=now)
        pdf_res: dict[str, Any] = {str(k): v for k, v in (built.get("pdf_export") or {}).items()}
        visible_title = str(built.get("title") or (draft.get("fields") or {}).get("topic_title") or "Belge")
        approved_md = str(built.get("markdown_text") or "").strip()

        fields_to_save: dict[str, Any] = {str(k): v for k, v in (draft.get("fields") or {}).items()}
        if approved_md:
            fields_to_save["approved_markdown"] = approved_md
        fields_to_save["approved_title"] = visible_title

        pdf_verification = verify_pdf_against_draft(
            str(pdf_res.get("file_path") or ""),
            draft,
            is_general_pdf=True,
        )
        content_ok = bool(pdf_verification.get("file_created") and pdf_verification.get("content_verified"))
        pdf_res["content_verification"] = pdf_verification
        pdf_res["document_id"] = draft["document_id"]
        final_status = "completed" if content_ok else "partial"

        updated_draft = self.catalog.update_official_document_draft(
            draft["document_id"],
            status=final_status,
            fields=fields_to_save,
            pdf_export=pdf_res,
        ) or draft

        fields: dict[str, Any] = {str(k): v for k, v in (updated_draft.get("fields") or {}).items()}
        lang_raw = str(fields.get("language") or "tr")
        lang_disp = "Türkçe" if lang_raw == "tr" else ("İngilizce" if lang_raw == "en" else lang_raw)
        tone_disp = "Resmî" if fields.get("tone") == "formal" else "Sade"
        is_simple_list = bool(fields.get("is_simple_list"))
        sig_val = False if (is_simple_list and fields.get("include_signature") is None) else bool(fields.get("include_signature"))
        sig_disp = "Eklendi" if sig_val else "Eklenmedi"
        date_pref = str(fields.get("date_pref") or "none")
        if date_pref == "none" or not pdf_res.get("document_date"):
            date_disp = "Tarihsiz (eklenmedi)"
        else:
            date_disp = str(pdf_res.get("document_date"))

        summary_lines = [
            f"**{visible_title}** seçtiğiniz tercihlerle PDF olarak hazırlandı ve kaydedildi.",
            "",
            f"- **Dil:** {lang_disp}",
            f"- **Üslup:** {tone_disp}",
            f"- **İmza Alanı:** {sig_disp}",
            f"- **Belge Tarihi:** {date_disp}",
        ]
        user_items = list(fields.get("user_items") or [])
        if user_items:
            items_summary = ", ".join(f"{it.get('quantity', '')} {it.get('item', '')}".strip() for it in user_items)
            summary_lines.append(f"- **Kalemler:** {items_summary}")
        if fields.get("archive_markdown"):
            summary_lines.append("")
            summary_lines.append(str(fields["archive_markdown"]))

        warnings: list[str] = []
        if not content_ok:
            for mf in pdf_verification.get("missing_fields") or []:
                warnings.append(str(mf))
            summary_lines.append("")
            summary_lines.append(
                "**PDF Doğrulama Uyarısı:** Dosya üretildi ancak şu istenen alanlar doğrulanamadı: "
                + "; ".join(warnings)
            )

        answer_text = redact_tc_numbers_in_text("\n".join(summary_lines))
        safe_prov = self._safe_provenance_summary(updated_draft["provenance"])
        citations = enrich_citations(updated_draft.get("citations") or [], catalog=self.catalog)

        contract = finalize_contract_fields(
            mode="general_pdf",
            knowledge_type="archive" if citations else "general",
            answer_text=answer_text,
            citations=citations,
            catalog=self.catalog,
            warnings=warnings,
            file_exports=[pdf_res],
            abstained=False,
            verified=content_ok,
            extra_coverage={
                "provider_used": "general_pdf_workflow",
                "document_id": updated_draft["document_id"],
                "task_id": updated_draft["task_id"],
                "field_provenance": safe_prov,
                "deliverable_verification": pdf_verification,
            },
        )

        chat_msg_record: Optional[dict[str, Any]] = None
        if append_chat_message and updated_draft.get("session_id"):
            chat_msg_record = self.catalog.append_chat_message(
                session_id=str(updated_draft["session_id"]),
                role="assistant",
                content=answer_text,
                mode="assistant",
                meta="Belge Hazırlama Asistanı · PDF Hazır" if content_ok else "Belge Hazırlama Asistanı · Doğrulama Uyarısı",
                provider_used="general_pdf_workflow",
                citations=contract["citations"],
                notes=[f"PDF oluşturuldu: {pdf_res['file_name']}"],
                file_exports=[pdf_res],
                status=final_status,
                coverage=contract["coverage"],
                warnings=contract["warnings"],
            )

        session_title = self._trigger_session_title_refresh(
            updated_draft,
            visible_title=visible_title,
            document_type="general_pdf",
        )

        return {
            "question": updated_draft["user_request"],
            "answer_text": answer_text,
            "provider_used": "general_pdf_workflow",
            "citations": contract["citations"],
            "security_notes": [f"Tercihli genel PDF oluşturuldu ({updated_draft['document_id']})."],
            "thinking": "",
            "executed_scripts": [],
            "pdf_export": pdf_res,
            "file_exports": [pdf_res],
            "status": final_status,
            "coverage": contract["coverage"],
            "calculations": [],
            "warnings": contract["warnings"],
            "task_id": updated_draft["task_id"],
            "document_id": updated_draft["document_id"],
            "interactive_cards": [],
            "provenance": safe_prov,
            "chat_message": chat_msg_record,
            "session_title": session_title,
        }

    def start_draft_revision_tc_workflow(
        self,
        *,
        question: str,
        task_id: str,
        session_id: Optional[str],
        revised_markdown: str,
        title: str,
        target_version_tag: str = "v1",
        person_name: Optional[str] = None,
        company_name: Optional[str] = None,
        project_or_site: Optional[str] = None,
        save_to_desktop: bool = False,
        now: Optional[datetime] = None,
        linked_document_id: Optional[str] = None,
        add_tc: bool = True,
        suppress_tc: bool = False,
        remove_date: bool = False,
        apply_company: Optional[str] = None,
        expand_detail: bool = False,
    ) -> dict[str, Any]:
        """Mevcut bir taslak yazı veya resmî yazışma (`official_letter`) üzerinde T.C./tarih/firma/detay
        güncellemesi istendiğinde doğrulanmış alanları ve belge düzenini koruyarak işlemi yürütür;
        eksik veya çelişkili T.C. varsa yalnızca ilgili T.C. soru kartını açar.
        """
        extracted = extract_official_document_fields(question, now=now)
        norm_revised = normalize_turkish((revised_markdown or "").lower())
        is_chat_wrapper = (
            "resmi yazisma duzeninde hazirlandi" in norm_revised
            or "tercihlerle pdf olarak" in norm_revised
        )

        base_draft: Optional[dict[str, Any]] = None
        clean_linked_id = str(linked_document_id or "").strip()
        if clean_linked_id:
            base_draft = self.catalog.get_official_document_draft(clean_linked_id)
        if base_draft is None and session_id and is_chat_wrapper:
            try:
                sess_drafts = self.catalog.list_session_document_drafts(session_id)[-10:]
            except Exception:
                sess_drafts = []
            for d_cand in reversed(sess_drafts):
                if (
                    d_cand.get("document_type") == "official_letter"
                    and not (d_cand.get("fields") or {}).get("revised_draft_markdown")
                ):
                    base_draft = d_cand
                    break

        is_existing_official_letter = bool(
            base_draft
            and base_draft.get("document_type") == "official_letter"
            and not (base_draft.get("fields") or {}).get("revised_draft_markdown")
        )

        if is_existing_official_letter and base_draft is not None:
            base_fields = dict(base_draft.get("fields") or {})
            base_prov = {
                k: (dict(v) if isinstance(v, dict) else v)
                for k, v in (base_draft.get("provenance") or {}).items()
            }
            base_citations = list(base_draft.get("citations") or [])

            eff_person = str(base_fields.get("assigned_person") or "").strip() or (
                (person_name or "").strip() or (extracted.get("assigned_person") or "").strip()
            )
            eff_project = str(base_fields.get("project_or_site") or "").strip() or (
                (project_or_site or "").strip() or (extracted.get("project_or_site") or "").strip()
            )
            clean_apply_comp = (apply_company or "").strip()
            if clean_apply_comp and not is_forbidden_issuing_company(clean_apply_comp):
                eff_company = clean_apply_comp
                base_prov["issuing_company"] = self._build_field_provenance(eff_company, "user_provided")
            else:
                eff_company = str(base_fields.get("issuing_company") or "").strip()
                if not eff_company and "issuing_company" not in base_prov:
                    base_prov["issuing_company"] = self._build_field_provenance("", "user_skipped")

            if suppress_tc:
                eff_require_tc = False
                tc_suppressed_flag = True
            elif add_tc:
                eff_require_tc = True
                tc_suppressed_flag = False
            else:
                eff_require_tc = bool(base_draft.get("require_tc_kimlik")) and not bool(base_fields.get("tc_suppressed"))
                tc_suppressed_flag = bool(base_fields.get("tc_suppressed"))

            clusters, new_citations, canonical_project = self._search_archive_person_records(
                eff_person or None,
                project_or_site=eff_project or None,
            )
            if canonical_project and not eff_project:
                eff_project = canonical_project

            archive_tc_sources = self._collect_candidate_tc_sources(clusters)
            distinct_tc_values = {s["tc_kimlik_no"] for s in archive_tc_sources if s.get("tc_kimlik_no")}
            distinct_tc_docs = {(s["doc_id"], s["version_id"]) for s in archive_tc_sources}

            same_doc_distinct_homonyms = (
                len(distinct_tc_values) >= 2
                and len(distinct_tc_docs) == 1
                and len({normalize_turkish(str(s.get("company_name") or "").lower()) for s in archive_tc_sources if s.get("company_name")}) >= 2
                and len({normalize_turkish(str(s.get("project_or_site") or "").lower()) for s in archive_tc_sources if s.get("project_or_site")}) >= 2
            )
            has_conflicting_tc_sources = (
                len(distinct_tc_values) >= 2
                and (len(distinct_tc_docs) >= 2 or not same_doc_distinct_homonyms)
            )

            explicit_tc = (extracted.get("tc_kimlik_no") or "").strip()
            existing_tc = str(base_fields.get("tc_kimlik_no") or "").strip()
            resolved_tc = ""
            tc_conflict = False
            tc_prov_entry: Optional[dict[str, Any]] = None

            if tc_suppressed_flag:
                resolved_tc = ""
                tc_prov_entry = self._build_field_provenance("", "suppressed", is_sensitive=True)
            elif eff_require_tc:
                if explicit_tc:
                    resolved_tc = explicit_tc
                    tc_prov_entry = self._build_field_provenance(resolved_tc, "user_provided", is_sensitive=True)
                elif existing_tc and validate_tc_kimlik_no(existing_tc)[0]:
                    resolved_tc = existing_tc
                    if isinstance(base_prov.get("tc_kimlik_no"), dict):
                        tc_prov_entry = dict(base_prov["tc_kimlik_no"])
                    else:
                        tc_prov_entry = self._build_field_provenance(resolved_tc, "session_draft", is_sensitive=True)
                elif has_conflicting_tc_sources:
                    tc_conflict = True
                elif len(distinct_tc_values) == 1 and archive_tc_sources:
                    src0 = archive_tc_sources[0]
                    resolved_tc = str(src0["tc_kimlik_no"])
                    tc_prov_entry = self._build_field_provenance(
                        resolved_tc,
                        "archive",
                        doc_id=src0.get("doc_id"),
                        version_id=src0.get("version_id"),
                        version_number=src0.get("version_number"),
                        modified_at=src0.get("modified_at"),
                        file_name=src0.get("file_name"),
                        page_number=src0.get("page_number"),
                        sheet_name=src0.get("sheet_name"),
                        row_index=src0.get("row_index"),
                        is_sensitive=True,
                    )
            else:
                resolved_tc = existing_tc
                if isinstance(base_prov.get("tc_kimlik_no"), dict):
                    tc_prov_entry = dict(base_prov["tc_kimlik_no"])

            eff_date_suppressed = (
                True
                if (remove_date or extracted.get("date_suppressed"))
                else (False if extracted.get("document_date") else bool(base_fields.get("date_suppressed")))
            )
            eff_doc_date = (
                ""
                if eff_date_suppressed
                else (extracted.get("document_date") or str(base_fields.get("document_date") or ""))
            )
            eff_role = str(base_fields.get("role_title") or extracted.get("role_title") or "şantiye şefi")
            eff_detail = "detailed" if expand_detail else str(base_fields.get("detail_level") or "normal")

            fields: dict[str, Any] = {
                "assigned_person": eff_person or "İlgili Personel",
                "project_or_site": eff_project,
                "role_title": eff_role,
                "issuing_company": eff_company,
                "signatory_name": str(base_fields.get("signatory_name") or ""),
                "signatory_title": str(base_fields.get("signatory_title") or ""),
                "document_date": eff_doc_date,
                "date_suppressed": eff_date_suppressed,
                "start_date": extracted.get("start_date") or str(base_fields.get("start_date") or ""),
                "delivery_date": extracted.get("delivery_date") or str(base_fields.get("delivery_date") or ""),
                "detail_level": eff_detail,
                "tc_kimlik_no": resolved_tc,
                "tc_suppressed": tc_suppressed_flag,
                "visible_title": str(base_fields.get("visible_title") or "ŞANTİYE ŞEFİ ATAMA YAZISI").strip(),
                "subject": str(base_fields.get("subject") or f"{tr_title_phrase(eff_role)} Ataması").strip(),
                "custom_duty_clause": str(base_fields.get("custom_duty_clause") or ""),
            }

            provenance = base_prov
            if "assigned_person" not in provenance:
                provenance["assigned_person"] = self._build_field_provenance(fields["assigned_person"], "session_draft")
            if fields["project_or_site"] and "project_or_site" not in provenance:
                provenance["project_or_site"] = self._build_field_provenance(fields["project_or_site"], "session_draft")
            if "signatory_name" not in provenance:
                provenance["signatory_name"] = self._build_field_provenance(
                    fields["signatory_name"],
                    "user_skipped" if not fields["signatory_name"] else "session_draft",
                )
            if eff_date_suppressed:
                provenance["document_date"] = self._build_field_provenance("", "suppressed")
            if tc_prov_entry is not None:
                provenance["tc_kimlik_no"] = tc_prov_entry
            elif eff_require_tc and not resolved_tc:
                provenance.pop("tc_kimlik_no", None)

            options_context = {
                "person_ambiguous": False,
                "candidate_persons": [],
                "tc_conflict": tc_conflict,
                "has_conflicting_tc_sources": has_conflicting_tc_sources,
                "archive_tc_sources": archive_tc_sources,
                "tc_manual_requested": False,
                "firm_ambiguous": False,
                "candidate_firms": [],
                "wants_immediate_blank_pdf": False,
                "ask_official_date_pref": False,
                "pending_manual_date": False,
                "is_official_letter_revision": True,
                "parent_document_id": base_draft["document_id"],
                "target_version_tag": target_version_tag,
            }

            merged_raw_cits: list[dict[str, Any]] = []
            seen_cit_keys: set[tuple[Any, Any, Any]] = set()
            for c_item in base_citations + list(new_citations or []):
                if not isinstance(c_item, dict):
                    continue
                ckey = (c_item.get("doc_id"), c_item.get("version_id"), c_item.get("page_number"))
                if ckey not in seen_cit_keys:
                    seen_cit_keys.add(ckey)
                    merged_raw_cits.append(c_item)
            enriched_citations = enrich_citations(merged_raw_cits, catalog=self.catalog)

            document_id = f"doc_{uuid.uuid4().hex[:12]}"
            draft = self.catalog.create_official_document_draft(
                document_id=document_id,
                task_id=task_id,
                session_id=session_id,
                document_type="official_letter",
                user_request=str(base_draft.get("user_request") or question),
                status="collecting",
                fields=fields,
                provenance=provenance,
                options_context=options_context,
                citations=enriched_citations,
                save_to_desktop=bool(save_to_desktop),
                require_tc_kimlik=eff_require_tc,
            )

            next_q_spec = self._determine_next_question_spec(draft)
            if next_q_spec is not None:
                q_row = self.catalog.create_official_document_question(
                    question_id=f"q_{uuid.uuid4().hex[:10]}",
                    document_id=document_id,
                    task_id=task_id,
                    session_id=session_id,
                    field_id=next_q_spec["field_id"],
                    prompt_text=next_q_spec["prompt_text"],
                    field_label=next_q_spec["field_label"],
                    options=next_q_spec["options"],
                    allow_free_text=True,
                    free_text_placeholder=next_q_spec["free_text_placeholder"],
                    is_sensitive=next_q_spec["is_sensitive"],
                )
                card = self._question_row_to_card_payload(q_row, draft)
                answer_text = str(next_q_spec["chat_message"])
                warnings = [next_q_spec["warning_summary"]]
                contract = finalize_contract_fields(
                    mode="official_document:clarification",
                    knowledge_type="archive" if enriched_citations else "general",
                    answer_text=answer_text,
                    citations=enriched_citations,
                    catalog=self.catalog,
                    warnings=warnings,
                    abstained=False,
                    verified=False,
                    missing_evidence=True,
                    needs_clarification=True,
                    extra_coverage={
                        "provider_used": "official_document_workflow",
                        "document_id": document_id,
                        "task_id": task_id,
                        "parent_document_id": base_draft["document_id"],
                        "target_version_tag": target_version_tag,
                        "field_provenance": self._safe_provenance_summary(draft["provenance"]),
                    },
                )
                return {
                    "question": question,
                    "answer_text": answer_text,
                    "provider_used": "official_document_workflow",
                    "citations": contract["citations"],
                    "security_notes": [
                        f"Resmî belge taslağı ({base_draft['document_id']}) korundu ve eksik/çelişkili T.C. kimlik bilgisi için soru kartı açıldı ({document_id})."
                    ],
                    "thinking": "",
                    "executed_scripts": [],
                    "pdf_export": None,
                    "file_exports": [],
                    "document_type": "official_letter",
                    "status": "needs_clarification",
                    "coverage": contract["coverage"],
                    "calculations": [],
                    "warnings": contract["warnings"],
                    "task_id": task_id,
                    "document_id": document_id,
                    "interactive_cards": [card],
                    "provenance": self._safe_provenance_summary(draft["provenance"]),
                }

            return self._complete_draft_and_generate_pdf(
                draft=draft,
                missing_fields_note=self._describe_missing_fields(draft),
                append_chat_message=False,
                now=now,
            )

        # Düz/genel metin taslağı revizyonu (örn. "önceki yazıyı genişlet ve T.C. ekle")
        eff_person = (
            (person_name or "").strip()
            or (extracted.get("assigned_person") or "").strip()
            or (_extract_person_name(revised_markdown) or "").strip()
        )
        eff_project = (
            (project_or_site or "").strip()
            or (extracted.get("project_or_site") or "").strip()
            or (_extract_project_from_text(revised_markdown) or "").strip()
        )
        eff_company = (
            (apply_company or "").strip()
            or (company_name or "").strip()
            or (extracted.get("issuing_company") or "").strip()
            or (_extract_company_from_text(revised_markdown, project_or_site=eff_project) or "").strip()
        )

        clusters, citations, canonical_project = self._search_archive_person_records(
            eff_person or None,
            project_or_site=eff_project or None,
        )
        if canonical_project and eff_project:
            eff_project = canonical_project

        archive_tc_sources = self._collect_candidate_tc_sources(clusters)
        distinct_tc_values = {s["tc_kimlik_no"] for s in archive_tc_sources if s.get("tc_kimlik_no")}
        distinct_tc_docs = {(s["doc_id"], s["version_id"]) for s in archive_tc_sources}

        same_doc_distinct_homonyms = (
            len(distinct_tc_values) >= 2
            and len(distinct_tc_docs) == 1
            and len({normalize_turkish(str(s.get("company_name") or "").lower()) for s in archive_tc_sources if s.get("company_name")}) >= 2
            and len({normalize_turkish(str(s.get("project_or_site") or "").lower()) for s in archive_tc_sources if s.get("project_or_site")}) >= 2
        )
        has_conflicting_tc_sources = (
            len(distinct_tc_values) >= 2
            and (len(distinct_tc_docs) >= 2 or not same_doc_distinct_homonyms)
        )

        explicit_tc = (extracted.get("tc_kimlik_no") or "").strip()
        resolved_tc = explicit_tc if not suppress_tc else ""
        tc_conflict = False
        tc_prov_entry_plain: Optional[dict[str, Any]] = None

        if suppress_tc:
            tc_prov_entry_plain = self._build_field_provenance("", "suppressed", is_sensitive=True)
        elif resolved_tc:
            tc_prov_entry_plain = self._build_field_provenance(resolved_tc, "user", is_sensitive=True)
        elif add_tc and has_conflicting_tc_sources:
            tc_conflict = True
        elif add_tc and len(distinct_tc_values) == 1 and archive_tc_sources:
            src0 = archive_tc_sources[0]
            resolved_tc = str(src0["tc_kimlik_no"])
            tc_prov_entry_plain = self._build_field_provenance(
                resolved_tc,
                "archive",
                doc_id=src0.get("doc_id"),
                version_id=src0.get("version_id"),
                version_number=src0.get("version_number"),
                modified_at=src0.get("modified_at"),
                file_name=src0.get("file_name"),
                page_number=src0.get("page_number"),
                sheet_name=src0.get("sheet_name"),
                row_index=src0.get("row_index"),
                is_sensitive=True,
            )

        fields = {
            "assigned_person": eff_person or "İlgili Personel",
            "project_or_site": eff_project,
            "role_title": extracted.get("role_title") or "ilgili görev",
            "issuing_company": eff_company,
            "signatory_name": extracted.get("signatory_name") or "",
            "signatory_title": extracted.get("signatory_title") or "",
            "document_date": "" if remove_date else (extracted.get("document_date") or ""),
            "date_suppressed": bool(remove_date or extracted.get("date_suppressed")),
            "start_date": extracted.get("start_date") or "",
            "delivery_date": extracted.get("delivery_date") or "",
            "tc_kimlik_no": resolved_tc,
            "tc_suppressed": bool(suppress_tc),
            "visible_title": (title or "Teknik Bilgilendirme ve Görevlendirme Yazısı").strip(),
            "subject": (title or "Teknik Bilgilendirme Yazısı").strip(),
            "custom_duty_clause": "",
            "revised_draft_markdown": revised_markdown,
            "target_version_tag": target_version_tag,
        }

        # Taslak revizyonunda yalnızca T.C. kartının sorulması için diğer alanları mevcut/atlanmış işaretle
        provenance = {
            "assigned_person": self._build_field_provenance(fields["assigned_person"], "session_draft"),
            "issuing_company": self._build_field_provenance(fields["issuing_company"] or "", "user_skipped" if not fields["issuing_company"] else "session_draft"),
            "signatory_name": self._build_field_provenance(fields["signatory_name"] or "", "user_skipped"),
        }
        if fields["project_or_site"]:
            provenance["project_or_site"] = self._build_field_provenance(fields["project_or_site"], "session_draft")
        if tc_prov_entry_plain is not None:
            provenance["tc_kimlik_no"] = tc_prov_entry_plain

        options_context = {
            "person_ambiguous": False,
            "candidate_persons": [],
            "tc_conflict": tc_conflict,
            "has_conflicting_tc_sources": has_conflicting_tc_sources,
            "archive_tc_sources": archive_tc_sources,
            "tc_manual_requested": False,
            "firm_ambiguous": False,
            "candidate_firms": [],
            "wants_immediate_blank_pdf": False,
            "ask_official_date_pref": False,
            "pending_manual_date": False,
            "is_draft_revision": True,
            "target_version_tag": target_version_tag,
        }

        document_id = f"doc_{uuid.uuid4().hex[:12]}"
        enriched_citations = enrich_citations(citations, catalog=self.catalog)
        draft = self.catalog.create_official_document_draft(
            document_id=document_id,
            task_id=task_id,
            session_id=session_id,
            document_type="official_letter",
            user_request=question,
            status="collecting",
            fields=fields,
            provenance=provenance,
            options_context=options_context,
            citations=enriched_citations,
            save_to_desktop=save_to_desktop,
            require_tc_kimlik=bool(add_tc and not suppress_tc),
        )

        next_q_spec = self._determine_next_question_spec(draft)
        if next_q_spec is not None:
            q_row = self.catalog.create_official_document_question(
                question_id=f"q_{uuid.uuid4().hex[:10]}",
                document_id=document_id,
                task_id=task_id,
                session_id=session_id,
                field_id=next_q_spec["field_id"],
                prompt_text=next_q_spec["prompt_text"],
                field_label=next_q_spec["field_label"],
                options=next_q_spec["options"],
                allow_free_text=True,
                free_text_placeholder=next_q_spec["free_text_placeholder"],
                is_sensitive=next_q_spec["is_sensitive"],
            )
            card = self._question_row_to_card_payload(q_row, draft)
            answer_text = (
                f"{revised_markdown}\n\n---\n\n"
                f"{next_q_spec['chat_message']}"
            )
            warnings = [next_q_spec["warning_summary"]]
            contract = finalize_contract_fields(
                mode="official_document:clarification",
                knowledge_type="archive" if enriched_citations else "general",
                answer_text=answer_text,
                citations=enriched_citations,
                catalog=self.catalog,
                warnings=warnings,
                abstained=False,
                verified=False,
                missing_evidence=True,
                needs_clarification=True,
                extra_coverage={
                    "provider_used": "official_document_workflow",
                    "document_id": document_id,
                    "task_id": task_id,
                    "target_version_tag": target_version_tag,
                    "field_provenance": self._safe_provenance_summary(draft["provenance"]),
                },
            )
            return {
                "question": question,
                "answer_text": answer_text,
                "provider_used": "official_document_workflow",
                "citations": contract["citations"],
                "security_notes": [
                    f"Hedef taslak ({target_version_tag}) genişletildi ve eksik/çelişkili T.C. kimlik bilgisi için soru kartı açıldı ({document_id})."
                ],
                "thinking": "",
                "executed_scripts": [],
                "pdf_export": None,
                "file_exports": [],
                "document_type": "plain",
                "status": "needs_clarification",
                "coverage": contract["coverage"],
                "calculations": [],
                "warnings": contract["warnings"],
                "task_id": task_id,
                "document_id": document_id,
                "interactive_cards": [card],
                "provenance": self._safe_provenance_summary(draft["provenance"]),
            }

        return self._complete_draft_and_generate_pdf(
            draft=draft,
            missing_fields_note=[],
            append_chat_message=False,
            now=now,
        )

    def _compose_official_letter_markdown(
        self,
        fields: dict[str, Any],
        *,
        require_tc_kimlik: bool = False,
        user_request: str = "",
    ) -> str:
        """Resmî yazının içeriğini doğrulanmış alanlardan oluşturur.

        Ayrıntılı metin istendiğinde ve yerel model erişilebilirse yapay zekâdan tekrar içermeyen,
        doğrulanmış alanlara bağlı gövde paragrafları ister; model kapalıysa veya tek bir alanı bile
        düşürürse/dayanaksız ifade eklerse temiz yapısal üretime düşer.
        """
        fallback_md = render_official_letter_markdown(fields, require_tc_kimlik=require_tc_kimlik)
        detail_level = str(fields.get("detail_level") or "normal").strip().lower()
        if detail_level != "detailed":
            return fallback_md
        if self._provider is None or not hasattr(self._provider, "call_ollama_api"):
            return fallback_md
        if self._ollama is not None and hasattr(self._ollama, "is_available"):
            try:
                if not self._ollama.is_available():
                    return fallback_md
            except Exception:
                return fallback_md

        company = str(fields.get("issuing_company") or "").strip()
        person = str(fields.get("assigned_person") or "").strip()
        project = str(fields.get("project_or_site") or "").strip()
        role = str(fields.get("role_title") or "şantiye şefi").strip()
        start_date = str(fields.get("start_date") or "").strip()
        delivery_date = str(fields.get("delivery_date") or "").strip()
        custom_duty = str(fields.get("custom_duty_clause") or "").strip()

        prompt_lines = [
            "Aşağıdaki DOĞRULANMIŞ alanlara dayanarak bir Türk resmî atama/görevlendirme yazısının YALNIZCA gövde paragraflarını (3 veya 4 farklı paragraf) yaz.",
            "KESİN KURALLAR:",
            "- Tablo, madde listesi, başlık (#), 'Tarih:', 'Konu:' veya imza bloğu YAZMA (bunlar dışarıdan eklenecek).",
            "- Aynı görevlendirme kararını farklı kelimelerle TEKRARLAMA; her paragraf ayrı bir operasyonel yönü (atama kararı, saha koordinasyonu ve takip kapsamı, iletişim/raporlama düzeni, resmî kapanış) anlatsın.",
            "- Dayanağı olmayan kanun maddesi, ceza/hukuki sorumluluk, mali imza yetkisi, ek unvan, 'imzalanmıştır' veya 'iki nüsha düzenlenmiştir' ibaresi ASLA yazma.",
            "- 'İstanbulzemin Asistan' ifadesini ASLA yazma.",
            "- Aşağıdaki doğrulanmış değerleri birebir koru:",
            f"  * Düzenleyen Firma: {company or '[Düzenleyen Firma Unvanı: ........................................]'}",
            f"  * Görevlendirilen Kişi: {person}",
            f"  * Görev: {role}",
            f"  * Proje / Şantiye: {project or 'ilgili proje sahası'}",
        ]
        if start_date:
            prompt_lines.append(f"  * Göreve Başlama Tarihi: {start_date}")
        if delivery_date:
            prompt_lines.append(f"  * Teslim Tarihi: {delivery_date}")
        if custom_duty:
            prompt_lines.append(f"  * Kullanıcının Özel Görev Cümlesi (birebir dahil et): {custom_duty}")
        prompt_lines.append("")
        prompt_lines.append("Yalnızca gövde paragrafları:")

        try:
            ai_raw = self._provider.call_ollama_api(
                "\n".join(prompt_lines),
                min_ctx=3072,
                multi_step=False,
                think_override=False,
            )
        except Exception:
            return fallback_md
        if not ai_raw or len(ai_raw.strip()) < 260:
            return fallback_md

        # AI gövdesini doğrula: yasaklı ifadeler, tablo, veya eksik doğrulanmış alan varsa güvenle fallback'e dön
        ai_clean = ai_raw.strip()
        ai_norm = normalize_turkish(ai_clean.lower())
        if any(bad in ai_norm for bad in ("imzalanmistir", "iki nusha", "istanbulzemin asistan", "| --- |", "malzeme 1", "belirtilecek")):
            return fallback_md
        if person and normalize_turkish(person.lower()) not in ai_norm:
            return fallback_md
        if project and normalize_turkish(project.lower()) not in ai_norm:
            return fallback_md
        if company and normalize_turkish(company.lower()) not in ai_norm:
            return fallback_md
        if custom_duty:
            duty_toks = [t for t in normalize_turkish(custom_duty.lower()).split() if len(t) >= 4]
            if duty_toks and sum(1 for t in duty_toks if t in ai_norm) < max(1, int(len(duty_toks) * 0.6)):
                return fallback_md

        ai_paras = [
            " ".join(p.split()).strip()
            for p in re.split(r"\n\s*\n+", ai_clean)
            if p.strip()
            and not p.strip().startswith(("#", "|", "Tarih:", "Konu:", "İmza:", "Yetkili İmza"))
        ]
        if len(ai_paras) < 2:
            return fallback_md

        # T.C. alanını ve imza/tarih/konu çerçevesini deterministik ve hatasız biçimde sar
        effective_require_tc = bool(require_tc_kimlik and not bool(fields.get("tc_suppressed")))
        tc_val = str(fields.get("tc_kimlik_no") or "").strip()
        if effective_require_tc:
            tc_line = f"Görevlendirilen Personel T.C. Kimlik No: {tc_val}" if tc_val else "T.C. Kimlik No: ........................"
            ai_paras.insert(1, tc_line)

        date_suppressed = bool(fields.get("date_suppressed"))
        doc_date = "" if date_suppressed else str(fields.get("document_date") or "").strip()
        subject = str(fields.get("subject") or f"{tr_title_phrase(role)} Ataması").strip()
        sig_name = str(fields.get("signatory_name") or "").strip()
        sig_title = str(fields.get("signatory_title") or "").strip()
        if is_forbidden_issuing_company(sig_name):
            sig_name = ""
        sig_block: list[str] = []
        if company and not is_forbidden_issuing_company(company):
            sig_block.append(company)
        if sig_name:
            sig_block.append(sig_name)
        if sig_title:
            sig_block.append(sig_title)
        if not sig_name and not sig_title:
            sig_block.append("Yetkili İmza")
            sig_block.append("Adı Soyadı / Unvanı: ........................")
        else:
            sig_block.append("İmza: ........................")

        parts: list[str] = []
        if doc_date:
            parts.append(f"Tarih: {doc_date}")
        parts.extend([f"Konu: {subject}", "", "\n\n".join(ai_paras), "", "\n".join(sig_block)])
        return "\n".join(parts)

    def _complete_draft_and_generate_pdf(
        self,
        *,
        draft: dict[str, Any],
        missing_fields_note: list[str],
        append_chat_message: bool,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {str(k): v for k, v in (draft.get("fields") or {}).items()}
        require_tc = bool(draft["require_tc_kimlik"]) and not bool(fields.get("tc_suppressed"))
        revised_draft_md = str(fields.get("revised_draft_markdown") or "").strip()

        if revised_draft_md:
            tc_val = str(fields.get("tc_kimlik_no") or "").strip()
            person_lbl = str(fields.get("assigned_person") or "").strip()
            if require_tc:
                if tc_val:
                    tc_line = (
                        f"İlgili Personel ({person_lbl}) T.C. Kimlik No: {tc_val}"
                        if person_lbl and person_lbl != "İlgili Personel"
                        else f"T.C. Kimlik No: {tc_val}"
                    )
                else:
                    tc_line = "T.C. Kimlik No: ........................"
                letter_md = f"{revised_draft_md}\n\n{tc_line}"
            else:
                letter_md = revised_draft_md
            visible_title = str(fields.get("visible_title") or "Teknik Bilgilendirme Yazısı")
            person_name = str(fields.get("assigned_person") or "").strip()
            file_name_hint = f"{visible_title} {person_name}".strip() if (person_name and person_name != "İlgili Personel") else visible_title
            pdf_layout_mode = "plain"
            pdf_doc_type = "plain"
        else:
            letter_md = self._compose_official_letter_markdown(
                fields,
                require_tc_kimlik=require_tc,
                user_request=str(draft.get("user_request") or ""),
            )
            # PDF başlığı ve dosya adı
            visible_title = str(fields.get("visible_title") or "ŞANTİYE ŞEFİ ATAMA YAZISI")
            person_name = str(fields.get("assigned_person") or "").strip()
            file_name_hint = f"{visible_title} {person_name}".strip() if person_name else visible_title
            pdf_layout_mode = "official_letter"
            pdf_doc_type = "official_letter"

        pdf_res: dict[str, Any] = {
            str(k): v
            for k, v in self.pdf_export.export_markdown_to_pdf(
                title=visible_title,
                markdown_text=letter_md,
                save_to_desktop=bool(draft.get("save_to_desktop")),
                status="completed",
                layout_mode=pdf_layout_mode,
                document_type=pdf_doc_type,
                file_name=file_name_hint,
                user_request=draft["user_request"],
                official_letter_date=None if fields.get("date_suppressed") else (fields.get("document_date") or None),
                suppress_document_date=bool(fields.get("date_suppressed")),
                now=now,
            ).items()
        }

        # İndirilen nihai PDF dosyasını açıp taslaktaki doğrulanmış kullanıcı talepleriyle karşılaştır
        pdf_verification = verify_pdf_against_draft(
            pdf_res.get("file_path") or "",
            draft,
            is_general_pdf=False,
        )
        content_ok = bool(pdf_verification.get("file_created") and pdf_verification.get("content_verified"))
        pdf_res["content_verification"] = pdf_verification
        pdf_res["document_id"] = draft["document_id"]
        final_status = "completed" if content_ok else "partial"

        fields_to_save = dict(fields)
        fields_to_save["approved_markdown"] = redact_tc_numbers_in_text(letter_md)
        fields_to_save["approved_title"] = visible_title

        updated_draft = self.catalog.update_official_document_draft(
            draft["document_id"],
            status=final_status,
            fields=fields_to_save,
            pdf_export=pdf_res,
        ) or draft

        # Sohbet metninde doğrulanan T.C. kimlik numarası açık olarak gösterilir.
        company_disp = fields.get("issuing_company") or "Boş bırakıldı (doldurulacak)"
        person_disp = fields.get("assigned_person") or "Belirtilmedi"
        project_disp = fields.get("project_or_site") or "Belirtilmedi"
        role_disp = fields.get("role_title") or "şantiye şefi"
        date_disp = (
            "Eklenmedi (kullanıcı tercihi)"
            if fields.get("date_suppressed") or not pdf_res.get("document_date")
            else str(pdf_res.get("document_date"))
        )
        sig_disp = " · ".join(str(x) for x in (fields.get("signatory_name"), fields.get("signatory_title")) if x) or "Boş bırakıldı (imza alanı hazır)"

        if revised_draft_md:
            tc_val_disp = str(fields.get("tc_kimlik_no") or "").strip()
            tc_status = (
                f"{tc_val_disp} (Doğrulandı · belgeye ve PDF'ye eklendi)"
                if tc_val_disp
                else "PDF'de boş bırakıldı"
            )
            summary_lines = [
                redact_tc_numbers_in_text(letter_md),
                "",
                "---",
                f"- **Hedef Taslak Sürümü:** {fields.get('target_version_tag') or 'v1'} (Genişletildi)",
                f"- **İlgili Kişi:** {person_disp}",
                f"- **T.C. Kimlik No:** {tc_status}",
            ]
        else:
            summary_lines = [
                f"**{visible_title}** resmî yazışma düzeninde hazırlandı ve PDF olarak kaydedildi.",
                "",
                f"- **Düzenleyen Firma:** {company_disp}",
                f"- **Görevlendirilen Kişi:** {person_disp}",
                f"- **Görev:** {tr_title_phrase(role_disp)}",
                f"- **Proje / Şantiye:** {project_disp}",
                f"- **Belge Tarihi:** {date_disp}",
                f"- **İmza Yetkilisi:** {sig_disp}",
            ]
            if fields.get("start_date"):
                summary_lines.append(f"- **Göreve Başlama Tarihi:** {fields['start_date']}")
            if fields.get("delivery_date"):
                summary_lines.append(f"- **Teslim Tarihi:** {fields['delivery_date']}")
            if require_tc:
                tc_val_disp = str(fields.get("tc_kimlik_no") or "").strip()
                tc_status = (
                    f"{tc_val_disp} (Doğrulandı · PDF'ye eklendi)"
                    if tc_val_disp
                    else "PDF'de boş bırakıldı"
                )
                summary_lines.append(f"- **T.C. Kimlik No:** {tc_status}")
            if missing_fields_note:
                summary_lines.append("")
                summary_lines.append(
                    "**Eksik / Boş Bırakılan Alanlar:** " + "; ".join(missing_fields_note) + "."
                )

        warnings: list[str] = []
        if missing_fields_note:
            warnings.append("Taslakta boş bırakılan alanlar var: " + ", ".join(missing_fields_note))
        if not content_ok:
            for mf in pdf_verification.get("missing_fields") or []:
                warnings.append(str(mf))
            summary_lines.append("")
            summary_lines.append(
                "**PDF Doğrulama Uyarısı:** Dosya üretildi ancak şu istenen alanlar doğrulanamadı: "
                + "; ".join(str(mf) for mf in (pdf_verification.get("missing_fields") or []))
            )

        answer_text = redact_tc_numbers_in_text("\n".join(summary_lines))

        citations = list(updated_draft.get("citations") or [])
        safe_prov = self._safe_provenance_summary(updated_draft["provenance"])

        contract = finalize_contract_fields(
            mode="official_document",
            knowledge_type="archive" if citations else "general",
            answer_text=answer_text,
            citations=citations,
            catalog=self.catalog,
            warnings=warnings,
            file_exports=[pdf_res],
            abstained=False,
            verified=content_ok,
            extra_coverage={
                "provider_used": "official_document_workflow",
                "document_id": updated_draft["document_id"],
                "task_id": updated_draft["task_id"],
                "field_provenance": safe_prov,
                "deliverable_verification": pdf_verification,
            },
        )

        chat_msg_record: Optional[dict[str, Any]] = None
        if append_chat_message and updated_draft.get("session_id"):
            chat_msg_record = self.catalog.append_chat_message(
                session_id=str(updated_draft["session_id"]),
                role="assistant",
                content=answer_text,
                mode="assistant",
                meta="Resmî Belge Asistanı · PDF Hazır" if content_ok else "Resmî Belge Asistanı · Doğrulama Uyarısı",
                provider_used="official_document_workflow",
                citations=contract["citations"],
                notes=[f"Resmî belge PDF'si oluşturuldu: {pdf_res['file_name']}"],
                file_exports=[pdf_res],
                status=final_status,
                coverage=contract["coverage"],
                warnings=contract["warnings"],
            )

        session_title = self._trigger_session_title_refresh(
            updated_draft,
            visible_title=visible_title,
            document_type=pdf_doc_type,
        )

        return {
            "question": updated_draft["user_request"],
            "answer_text": answer_text,
            "provider_used": "official_document_workflow",
            "citations": contract["citations"],
            "security_notes": [f"Resmî belge PDF'si oluşturuldu ({updated_draft['document_id']})."],
            "thinking": "",
            "executed_scripts": [],
            "pdf_export": pdf_res,
            "file_exports": [pdf_res],
            "document_type": pdf_doc_type,
            "status": final_status,
            "coverage": contract["coverage"],
            "calculations": [],
            "warnings": contract["warnings"],
            "task_id": updated_draft["task_id"],
            "document_id": updated_draft["document_id"],
            "interactive_cards": [],
            "provenance": safe_prov,
            "chat_message": chat_msg_record,
            "session_title": session_title,
        }

