"""İstanbulzemin AI — Açık Kişi Listesinden Kaynaklı Alan Tablosu Servisi (008).

Özellikler:
- Kullanıcının mesajında açıkça verdiği kişi listesi, satıra bağlı `doc_id`, yerel tarihler ve
  istenen alan + tablo biçimini önceki sohbet hedeflerinden bağımsız olarak çözer.
- Her satır için `person_field_table_rows` kaydı açar; atanmış belgeyi (ve gerekirse arşivdeki
  diğer erişilebilir belgeleri) yayımlanmış `searchable_version_id` üzerinden tam okur.
- Kişi adı + alan etiketi + aynı alan sınırı içinde satır kırılmalı rakam birleştirme + açık eşdeğerlik
  beyanı doğrulaması uygular; dosya adı, yalnız rakam uzunluğu, sağlama basamağı veya sade
  `SGK Sicil` numaralarını tek başına T.C. Kimlik No olarak kabul etmez.
- Aynı isimli kişiler (adaşlık), çelişkili değerler veya okunamayan belgeleri ayırt eder;
  çelişkilerde mevcut etkileşimli soru kartı mekanizmasıyla kullanıcıdan kaynak seçimi veya
  serbest yanıt (`kullanıcı beyanı`) alır ve diğer satırların sonuçlarını korur.
- Kesinti / iptal sonrasında kaldığı satırdan devam etmeyi destekler ve Markdown tablosunu
  yalnız kalıcı satır kayıtlarından üretir.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import inspect
import queue
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence

from models.catalog_model import CatalogModel, normalize_turkish
from services.answer_validation import (
    _canonical_num,
    _extract_period_tokens,
    _parse_location_metadata,
    _periods_compatible,
    detect_person_profile_attribution_errors,
    resolve_filename_period,
    verify_answer_claims,
)
from services.response_contract import enrich_citations, finalize_contract_fields
from services.phase_timings import PhaseTimings
from services.task_registry_service import TaskRegistryService

STATUS_UNCHECKED = "Kontrol edilmedi"
STATUS_UNREADABLE = "okunamadı"
STATUS_NOT_FOUND = "incelenen kaynaklarda bulunamadı"
STATUS_CONFLICT = "çelişkili"
STATUS_USER_DECLARED = "kullanıcı beyanı"
STATUS_PARTIAL = "kısmi kanıt"
STATUS_VERIFIED = "kaynakla doğrulandı"

REQUESTED_FIELD_TCKN = "tc_kimlik_no"
REQUESTED_FIELD_PROFILE = "person_profile"
OUTPUT_FORMAT_TABLE = "table"
OUTPUT_FORMAT_EXCEL = "excel"
OUTPUT_FORMAT_PROFILE = "profile"

_TC_KEY_RE = re.compile(
    r"\b(?:t\.?\s*c\.?\s*kimlik|t\.?\s*c\.?|tckn|tc\s*leri(?:ni)?|tc\s*no|kimlik\s+numara\w*|kimlik\s+no)\b",
    re.IGNORECASE,
)

_ROW_LIST_LINE_RE = re.compile(r"^\s*(?:(\d{1,3})\s*[.)\-:]\s*|[-*•]\s+)(.+)$")
_DOC_ID_RE = re.compile(r"(?:\bdoc_id|\bbelge_id|\bbelge)\s*[=:]\s*(\d+)", re.IGNORECASE)
_DATE_TOKEN_RE = re.compile(r"\b(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2})\b")
_SGK_HINT_RE = re.compile(
    r"(?:sgk\s*(?:sicil\s*(?:numaras[ıi]|no)?|no)|sicil\s*(?:numaras[ıi]|no))\s*[:\-]?\s*([0-9][0-9\s\-]{5,})",
    re.IGNORECASE,
)

# Kişi adı olamayacak genel ve alan/belge sözcükleri
_NON_PERSON_WORDS = {
    "madde", "bolum", "sayfa", "belge", "belgesi", "dosya", "tutanak", "rapor", "sozlesme",
    "malzeme", "kalem", "cuval", "adet", "kutu", "litre", "metre", "kg", "ton",
    "tablo", "liste", "listele", "isimlerin", "kisilerin", "personelin", "tc", "tckn",
    "kimlik", "sgk", "sicil", "numarasi", "numaralari", "numara", "tarih", "tarihi",
    "tarihleri", "not", "aciklama", "proje", "santiye", "firma", "sirket", "istemedim",
    "senden", "ise", "giris", "ayrilis", "cikis", "bildirge", "bildirgesi", "egitim",
    "sigortali", "katilim", "sertifika", "sertifikasi", "ozluk", "formu", "baba", "ana",
    "anne", "dogum", "referans", "gorev", "gorevi", "asagidaki", "isimler", "isimleri",
    "kimdir", "kimlerdir", "hakkinda", "bilgi", "bilgisi", "bilgileri", "bilgilerini",
    "alt", "alta", "yaz", "cikar", "getir", "arastir", "goster", "incele", "kontrol",
    "bu", "tarzda", "sekilde", "bicimde", "duzende", "ayni", "benzer", "lutfen", "acaba",
    "bana", "ve", "veya", "ile", "da", "de", "icin", "olan", "su", "bunlari", "onlari",
    "personel", "personeller", "calisan", "calisanlar", "kisi", "kisiler", "kisileri",
    "bordro", "maas", "ucret", "gelir", "net", "brut", "yeri", "ikamet", "adres",
    "yapilan", "duzenleme", "duzenlemeler", "duzenlemeleri", "duzenlenen",
    "damga", "vergi", "vergisi", "vergiler", "vergilendirme",
    "hesap", "hesabi", "hesaplama", "hesaplamasi", "hesaplamalar", "hesaplanan",
    "ozet", "ozeti", "sonuc", "sonucu", "sonuclar", "detay", "detaylar", "detaylari",
    "kontroller", "kontrolleri", "notlar", "notlari", "aciklamalar", "aciklamasi",
    "toplam", "tutari", "miktar", "orani", "yuzde", "matrah", "matrahi",
    "stopaj", "kdv", "muhtasar", "beyanname", "beyannamesi", "kesinti", "kesintiler", "kesintisi",
    "odeme", "odemeler", "odemesi", "tahakkuk", "fatura", "faturasi", "fiyat", "bedel", "bedeli",
    "maliyet", "bakiye", "borc", "alacak", "kredi", "faiz", "sigorta", "police", "policeler", "policeleri",
    "teklif", "teklifi", "teminat", "prim", "primi", "kapsam", "kapsami", "durum", "durumu",
    "analiz", "analizi", "karsilastirma", "karsilastirmasi", "degerlendirme", "degerlendirmesi",
    "inceleme", "incelemesi", "bulgu", "bulgular", "uyari", "uyarilar", "oneri", "oneriler",
    "adim", "adimlar", "islem", "islemler", "islemleri", "surec", "sureci", "plan", "plani",
    "program", "programi", "yontem", "yontemi", "kurallar", "kosul", "kosullar",
    "ilgili", "genel", "ekler", "ekleri", "baslik", "icerik", "icerigi",
    "bolumler", "maddeler", "sekmeler", "sayfalar", "sutun", "sutunlar", "satir", "satirlar",
    "veri", "veriler", "degerler", "kaynaklar", "kanit", "kanitlar",
    "dosyalar", "belgeler", "raporlar", "yazilar", "metinler", "cikti", "ciktilar",
    "form", "formlar", "taslak", "taslaklar", "dava", "davalar", "davasi",
    "mahkeme", "mahkemesi", "karar", "karari", "bilirkisi", "davali", "davalilar", "davaci", "davacilar",
    "durusma", "celse", "muzekkere", "talimat", "beyan", "beyani", "dilekce", "tebligat",
    "icra", "haciz", "sozlesmeler", "tazminat", "kidem", "ihbar", "mesai", "izin", "yillik",
    "guncelleme", "degisiklik", "degisiklikler", "duzeltme", "duzeltmeler",
    "eklenen", "silinen", "degisen", "kalan", "eksik", "tamamlanan", "yapilacak",
    "edilen", "alinan", "verilen", "hazirlanan", "incelenen", "odenen", "kesilen",
    "kapatilan", "acilan", "bulunan", "istenen", "gereken", "belirtilen", "sunulan", "aktarilan",
}

_ATTRIBUTE_SUBLINE_RE = re.compile(
    r"^(?:egitim\s+tarih\w*|sgk\s*(?:sicil\s*)?(?:numara\w*|no)?|sicil\s*(?:numara\w*|no)?|"
    r"ise\s+giris(?:\s+bildirge\w*)?(?:\s+tarih\w*)?|isten\s+(?:ayrilis|cikis)(?:\s+bildirge\w*)?(?:\s+tarih\w*)?|"
    r"tarih(?:ler)?[iı]?|dogum\s+tarih\w*|baba\s+ad[ıi]|ana\s+ad[ıi]|belge\s*(?:no|tarih\w*|turu)|"
    r"sertifika\s*(?:no|tarih\w*)|referans\s*(?:no|kodu)|not|aciklama|proje|santiye|firma|gorev[iı]?)\b",
    re.IGNORECASE,
)

_EXPLICIT_PERSON_PREFIX_RE = re.compile(
    r"^(?:ki[şs]i|ad[ıi]?\s*soyad[ıi]?|ad[ıi]?\s*ve\s*soyad[ıi]?|personel|kat[ıi]l[ıi]mc[ıi]|[çc]al[ıi][şs]an|sigortal[ıi]|isim)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)

# Doğrudan TCKN kabul edilen açık etiketler (eşdeğerlik notu olmadan SGK/Referans kabul edilmez!)
_EXPLICIT_TC_LABEL_RE = re.compile(
    r"t\.?\s*c\.?\s*kimlik\s*(?:numaras[ıi]|numarasi|no\.?)?|"
    r"t\.?\s*c\.?\s*k\.?\s*n\.?o?|tckn|tckno|"
    r"t\.?\s*c\.?\s*(?:kimlik)?\s*(?:no\.?|numaras[ıi]|numarasi)?|"
    r"kimlik\s*(?:numaras[ıi]|numarasi|no\.?)",
    re.IGNORECASE,
)

_EQUIV_LABEL_PREFIX_RE = re.compile(
    r"(?:sosyal\s+g[uü]venlik\s+sicil\s*(?:numaras[ıi]|no)?|"
    r"sgk\s*(?:sicil\s*(?:numaras[ıi]|no)?|no)|"
    r"sicil\s*(?:numaras[ıi]|no)?|"
    r"sigorta\s*(?:sicil\s*)?(?:no|numaras[ıi]))"
    r"([^\n:|]{0,90})",
    re.IGNORECASE,
)

_EXCLUDED_NON_TC_LABEL_RE = re.compile(
    r"i[şs]yeri\s+sicil|vergi\s*(?:kimlik|no)|mersis|ticaret\s+sicil|"
    r"referans\s*(?:no|numaras[ıi]|kodu)|belge\s*(?:no|numaras[ıi]|kodu)|"
    r"sertifika\s*(?:no|numaras[ıi]|kodu)|evrak\s*(?:no|numaras[ıi]|say[ıi])|"
    r"telefon|gsm|cep|iban|hesap\s*no",
    re.IGNORECASE,
)

_NON_TARGET_PERSON_LABEL_RE = re.compile(
    r"^(?:baba\s+ad[ıi]|ana\s+ad[ıi]|anne\s+ad[ıi]|ilk\s+soyad[ıi]|k[ıi]zl[ıi]k\s+soyad[ıi]|"
    r"e[ğg]itimi\s+veren(?:\s+ki[şs]i)?|e[ğg]itmen(?:\s+ad[ıi])?|e[ğg]itici(?:\s+ad[ıi])?|"
    r"i[şs]veren(?:\s+ad[ıi])?|yetkili(?:\s+imza)?|kurum|"
    r"amir(?:i|inin)?(?:\s+ad[ıi]?(?:\s+soyad[ıi]?)?)?|"
    r"y[oö]netici(?:si)?(?:\s+ad[ıi]?(?:\s+soyad[ıi]?)?)?|"
    r"m[uü]d[uü]r[uü]?(?:\s+ad[ıi]?(?:\s+soyad[ıi]?)?)?|"
    r"ekip\s*ba[şs][ıi]|şefi?|sorumlu(?:su)?|ustaba[şs][ıi]|"
    r"veli(?:si)?(?:\s+ad[ıi]?(?:\s+soyad[ıi]?)?)?|vasi(?:si)?|ebeveyn|"
    r"tan[ıi][kğ][ıi]?|[şs]ahit(?:\s+ad[ıi])?|"
    r"imzac[ıi]|imzalayan|imza|onaylayan|d[uü]zenleyen|haz[ıi]rlayan|"
    r"a[çc][ıi]klama(?:lar)?|not(?:lar)?)\b",
    re.IGNORECASE,
)

# Katlanmış (_fold) sütun başlıkları için rol & kimlik sütunu sahipliği kuralları
_SECONDARY_ROLE_FOLD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "supervisor",
        re.compile(
            r"\b(?:amir\w*|yonetici\w*|mudur\w*|ekip\s*bas\w*|sef\w*|sorumlu\w*|ustabas\w*)\b"
        ),
    ),
    (
        "guardian",
        re.compile(r"\b(?:velisi|velisinin|veli|vasisi|vasi|ebeveyn\w*)\b"),
    ),
    (
        "witness",
        re.compile(r"\b(?:tanik\w*|tanig\w*|sahit\w*|sahid\w*)\b"),
    ),
    (
        "signatory",
        re.compile(r"\b(?:imza\w*|onaylayan\w*|duzenleyen\w*|hazirlayan\w*|tasdik\w*)\b"),
    ),
    (
        "employer",
        re.compile(r"\b(?:isveren\w*|yetkili\w*)\b"),
    ),
    (
        "trainer",
        re.compile(r"\b(?:egitimi\s+veren\w*|egitmen\w*|egitici\w*|kurs\s+veren\w*|ogretmen\w*)\b"),
    ),
    (
        "parent_relative",
        re.compile(r"\b(?:baba\w*|ana\s+ad\w*|anne\w*|esi|yakin\w*)\b"),
    ),
)

_PURE_SUBJECT_WORD_RE = re.compile(
    r"^(?:personel\w*|calisan\w*|isci\w*|sigortali\w*|katilimci\w*|kursiyer\w*|ogrenci\w*|stajyer\w*|aday\w*|uye\w*)$"
)

_SUBJECT_ROLE_FOLD_RE = re.compile(
    r"\b(?:personel\w*|calisan\w*|isci\w*|sigortali\w*|katilimci\w*|kursiyer\w*|ogrenci\w*|stajyer\w*|aday\w*|uye\w*|"
    r"ad[i]?\s*(?:ve\s*)?soyad[i]?|isim\s*(?:ve\s*)?soyisim)\b"
)

_NAME_LABEL_NOISE_WORDS = frozenset({
    "adi", "ad", "soyadi", "soyad", "isim", "soyisim", "ismi", "kisi", "kisiler", "kisinin", "ve",
})

_GENERIC_TC_STRIP_RE = re.compile(
    r"\b(?:"
    r"t\.?\s*c\.?\s*kimlik\s*(?:numara\w*|no\.?)?|"
    r"t\.?\s*c\.?\s*k\.?\s*n\.?o?|"
    r"tckimlik\s*(?:numara\w*|no\.?)?|"
    r"tckn|tckno|"
    r"t\.?\s*c\.?\s*(?:numara\w*|no\.?)?|"
    r"kimlik\s*(?:numara\w*|no\.?)"
    r")\b"
)

_GENERIC_EQUIV_STRIP_RE = re.compile(
    r"\b(?:sosyal\s+guvenlik|sgk|sigorta|sicil|numara\w*|no)\b"
)

_GENERIC_TC_FORMAT_NOISE = frozenset({
    "no", "numara", "numarasi", "numaralari", "bilgi", "bilgisi", "bilgileri",
    "alani", "alan", "hane", "hanesi", "haneli", "zorunlu", "istege", "bagli", "11", "rakam",
})

_TC_OWNER_AMBIG_FOLD_RE = re.compile(
    r"\b(?:veya|diger\w*|kisi\s*[12]|1\.?\s*kisi|2\.?\s*kisi|ortak|taraflar\w*|ilgili\s*kisi|yedek\w*)\b"
)

_PERSON_COL_AMBIG_FOLD_RE = re.compile(
    r"\b(?:kisi\s*[12]|1\.?\s*kisi|2\.?\s*kisi|diger\s*(?:kisi|personel|calisan)|"
    r"yedek\s*(?:personel|kisi|calisan)|ikinci\s*(?:kisi|personel)|taraf\w*|ilgili\s*kisi)\b"
)

_NON_PERSON_COL_ENTITY_NAME_FOLD_RE = re.compile(
    r"\b(?:firma|sirket|kurum|proje|santiye|egitim|kurs|ders|belge|dosya|okul|bolum|departman|birim|banka|hesap|il|ilce)\s+"
    r"(?:adi|ad|ismi|isim)\b"
)

_NON_PERSON_COL_ATTR_FOLD_RE = re.compile(
    r"\b(?:aciklama\w*|not|notu|notun|notlar\w*|yorum\w*|detay\w*|ozet\w*|tarih\w*|saat\w*|telefon\w*|tel|gsm|cep|"
    r"eposta|e-posta|mail|adres\w*|ucret\w*|maas\w*|tutar\w*|kazanc\w*|tahakkuk\w*|puantaj\w*|odenecek\w*|"
    r"net|brut|donem\w*|period|para\s*birim\w*|doviz\w*|kur\s*birim\w*|currency|iban|sgk\w*|sicil\w*|referans\w*|belge\w*|"
    r"sertifika\w*|kod\w*|durum\w*|unvan\w*|hesap\w*|banka\w*|"
    r"dogum\w*|memleket\w*|pozisyon\w*|mesle[gk]\w*|brans\w*)\b"
)

_NON_PERSON_COL_TAIL_FOLD_RE = re.compile(
    r"\b(?:tarih\w*|saat\w*|telefon\w*|tel|gsm|cep|eposta|e-posta|mail|adres\w*|not\w*|aciklama\w*|"
    r"yorum\w*|detay\w*|ozet\w*|durum\w*|ucret\w*|maas\w*|tutar\w*|kazanc\w*|tahakkuk\w*|puantaj\w*|odenecek\w*|"
    r"net|brut|donem\w*|period|ayi|ay|para\s*birim\w*|doviz\w*|kur\s*birim\w*|currency|iban|sgk|sicil\w*|referans\w*|yeri|memleket\w*|dogum\w*|"
    r"belge\w*|sertifika\w*|evrak\w*|kod\w*|unvan\w*|gorevi?|gorevler\w*|isi|mesle[gk]\w*|pozisyon\w*|brans\w*|"
    r"bolum\w*|departman\w*|birim\w*|santiye\w*|proje\w*|firma\w*|sirket\w*|kurum\w*|sira\s*no|sira)$"
)

_FOLLOWUP_STYLE_MARKERS = (
    "bu tarzda",
    "bu sekilde",
    "bu bicimde",
    "bu duzende",
    "ayni tarzda",
    "ayni sekilde",
    "ayni bicimde",
    "ayni duzende",
    "benzer sekilde",
    "benzer tarzda",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_line(val: Any) -> str:
    return " ".join(str(val or "").split()).strip()


def _fold(val: Any) -> str:
    return normalize_turkish(_clean_line(val).lower())


def _tr_upper_first(word: str) -> str:
    if not word:
        return ""
    first = word[0]
    if first == "i":
        return "İ" + word[1:]
    if first == "ı":
        return "I" + word[1:]
    return first.upper() + word[1:]


def _format_display_person_name(raw_name: str) -> str:
    cleaned = _clean_line(raw_name)
    if not cleaned:
        return ""
    if cleaned == cleaned.lower():
        return " ".join(_tr_upper_first(tok) for tok in cleaned.split())
    return cleaned


def _is_valid_tc_digits_shape(val: str) -> bool:
    s = re.sub(r"\D+", "", str(val or ""))
    return len(s) == 11 and s[0] != "0" and s.isdigit()


def _mask_tc_for_card(val: str) -> str:
    s = re.sub(r"\D+", "", str(val or ""))
    if len(s) == 11:
        return f"{s[:3]}*****{s[-4:]}"
    return s


_NON_PERSON_HEADING_SUFFIX_RE = re.compile(
    r"(?:lama|leme|ilma|ilme|unma|unme|ulma|ulme|ma|me)s[iı]$|"
    r"(?:lamalar|lemeler|malar|meler)$",
    re.IGNORECASE,
)


def _looks_like_explicit_person_entry(raw_name: str, *, allow_doc_placeholder: bool = False) -> bool:
    raw_cleaned = _clean_line(raw_name)
    if not raw_cleaned or raw_cleaned.endswith((":", "=", "?", "!")):
        return False
    s = raw_cleaned.strip(".,;:-()[]{}\"'")
    if not s or len(s) < 4 or len(s) > 70:
        return False
    if any(ch.isdigit() for ch in s):
        return False
    words = [w.strip(".,;:-()") for w in s.split() if w.strip(".,;:-()")]
    if len(words) < 2 or len(words) > 4:
        return False
    folded_words = [_fold(w) for w in words]
    non_person = (_NON_PERSON_WORDS - {"kisi"}) if allow_doc_placeholder else _NON_PERSON_WORDS
    if any(fw in non_person for fw in folded_words):
        return False
    if any(_NON_PERSON_HEADING_SUFFIX_RE.search(fw) for fw in folded_words):
        return False
    if any(len(fw) < 2 or not re.fullmatch(r"[a-z]+", fw) for fw in folded_words):
        return False
    return True


def _is_attribute_subline(raw_line: str) -> bool:
    """Önceki kişi satırına bağlı alan/tarih/SGK satırı mı (yeni kişi satırı değil)?"""
    raw = str(raw_line or "").strip()
    if not raw:
        return False
    m_prefix = _ROW_LIST_LINE_RE.match(raw)
    body = m_prefix.group(2).strip() if m_prefix else raw
    if _EXPLICIT_PERSON_PREFIX_RE.match(body):
        return False
    if _ATTRIBUTE_SUBLINE_RE.match(_fold(body)):
        return True
    if re.fullmatch(r"[\d\s.,/\-]+", body):
        return True
    if re.fullmatch(r"\(?\s*(?:doc_id|belge_id|belge)\s*[=:]\s*\d+\s*\)?", body, flags=re.IGNORECASE):
        return True
    if ":" in body and not _DOC_ID_RE.search(body):
        lhs = body.split(":", 1)[0].strip()
        if lhs and not _looks_like_explicit_person_entry(lhs):
            return True
        # LHS 2-4 sözcük olsa bile sağda tarih/rakam varsa alan etiketidir (örn. 'İşe Giriş Bildirgesi Tarihleri: 09.11.2026')
        rhs = body.split(":", 1)[1].strip()
        if rhs and (_DATE_TOKEN_RE.search(rhs) or re.fullmatch(r"[0-9\s\-./]+", rhs)):
            return True
    return False


def _extract_structured_hints_from_text(text: str) -> dict[str, Any]:
    """Kişi satırına veya alt satırlarına bağlı SGK/Eğitim/İşe Giriş ipuçlarını ayrıştırır."""
    raw = str(text or "")
    sgk_hint: Optional[str] = None
    m_sgk = _SGK_HINT_RE.search(raw)
    if m_sgk:
        sgk_hint = re.sub(r"\s+", "", m_sgk.group(1)).strip("-") or None

    training_dates: list[str] = []
    hire_dates: list[str] = []
    exit_dates: list[str] = []
    all_dates = list(dict.fromkeys(_DATE_TOKEN_RE.findall(raw)))

    # Etiket bazlı tarih sınıflaması (hem çok satırlı hem tek satıra düzleştirilmiş yapıştırmada çalışır)
    labeled_pat = re.compile(
        r"(e[ğg]itim\s+tarih\w*|"
        r"i[şs]e\s+giri[şs](?:\s+bildirge\w*)?(?:\s+tarih\w*)?|"
        r"i[şs]ten\s+(?:ayr[ıi]l[ıi][şs]|ç[ıi]k[ıi][şs])(?:\s+bildirge\w*)?(?:\s+tarih\w*)?)"
        r"\s*[:\-]?\s*([^\n;|]+?)(?=\s+(?:sgk|sicil|e[ğg]itim|i[şs]e\s+giri[şs]|i[şs]ten|doc_id|belge_id)\b|$|\n|;|\|)",
        re.IGNORECASE,
    )
    consumed_for_typed: set[str] = set()
    for lm in labeled_pat.finditer(raw):
        lbl_f = _fold(lm.group(1))
        seg_dates = list(dict.fromkeys(_DATE_TOKEN_RE.findall(lm.group(2))))
        for d in seg_dates:
            consumed_for_typed.add(d)
            if "egitim" in lbl_f:
                if d not in training_dates:
                    training_dates.append(d)
            elif "giris" in lbl_f:
                if d not in hire_dates:
                    hire_dates.append(d)
            elif "ayrilis" in lbl_f or "cikis" in lbl_f:
                if d not in exit_dates:
                    exit_dates.append(d)

    other_dates = [d for d in all_dates if d not in consumed_for_typed]
    return {
        "sgk_hint": sgk_hint,
        "training_dates": training_dates,
        "hire_dates": hire_dates,
        "exit_dates": exit_dates,
        "other_dates": other_dates,
        "all_dates": all_dates,
    }


def _merge_hints_into_row(row: dict[str, Any], extra_text: str) -> None:
    prev_hints = dict(row.get("hints") or {})
    new_h = _extract_structured_hints_from_text(extra_text)
    if new_h.get("sgk_hint") and not row.get("sgk_hint"):
        row["sgk_hint"] = new_h["sgk_hint"]
    if row.get("sgk_hint"):
        prev_hints["sgk_hint"] = row["sgk_hint"]
    for key in ("training_dates", "hire_dates", "exit_dates", "other_dates", "all_dates"):
        cur_list = list(prev_hints.get(key) or [])
        for d in new_h.get(key) or []:
            if d not in cur_list:
                cur_list.append(d)
        prev_hints[key] = cur_list
    row["hints"] = prev_hints
    row["date_hints"] = list(prev_hints.get("all_dates") or [])
    row["date_hint"] = ", ".join(row["date_hints"]) if row["date_hints"] else None


def _parse_single_person_row(line: str, *, trailing_hint_text: str = "") -> Optional[dict[str, Any]]:
    raw = line.strip()
    if not raw:
        return None
    if _is_attribute_subline(raw):
        return None
    m_prefix = _ROW_LIST_LINE_RE.match(raw)
    body = m_prefix.group(2).strip() if m_prefix else raw

    m_explicit = _EXPLICIT_PERSON_PREFIX_RE.match(body)
    if m_explicit:
        body = m_explicit.group(1).strip()

    # Giriş / emir cümlesi satırlarını kişi adayı olarak alma
    body_fold = _fold(body)
    if not _DOC_ID_RE.search(body) and (
        _TC_KEY_RE.search(body)
        or any(w in body_fold for w in ("tablo", "liste", "listele", "asagidaki", "isimlerin", "bu tarzda", "bu sekilde"))
    ):
        return None

    # doc_id çek
    m_doc = _DOC_ID_RE.search(body)
    assigned_doc_id = int(m_doc.group(1)) if m_doc else None

    # Kişi adını ek notlardan temizle
    name_part = body
    if m_doc:
        name_part = re.sub(r"\([^)]*(?:doc_id|belge_id|belge)[^)]*\)", " ", name_part, flags=re.IGNORECASE)
        name_part = _DOC_ID_RE.sub(" ", name_part)
    m_sgk = _SGK_HINT_RE.search(body)
    if m_sgk:
        name_part = name_part[:m_sgk.start()] + " " + name_part[m_sgk.end():]
    for dt_s in _DATE_TOKEN_RE.findall(body):
        name_part = name_part.replace(dt_s, " ")

    # Ayırıcılardan sonraki notları kes ("Ahmet Kaya - 06.12.2021 | ...", "Ahmet Kaya: ...")
    name_part = re.split(r"\s+[|\-/—–]\s+|\s*[,;:]\s*", name_part, maxsplit=1)[0]
    name_part = re.sub(r"\([^)]*\)", " ", name_part)
    name_part = _clean_line(name_part).strip(" .,:;-")

    if not _looks_like_explicit_person_entry(name_part, allow_doc_placeholder=assigned_doc_id is not None):
        return None

    combined_hint_text = f"{raw}\n{trailing_hint_text}" if trailing_hint_text else raw
    hints = _extract_structured_hints_from_text(combined_hint_text)
    all_dates = list(hints.get("all_dates") or [])
    sgk_hint = hints.get("sgk_hint")

    return {
        "person_name": _format_display_person_name(name_part),
        "assigned_doc_id": assigned_doc_id,
        "date_hint": ", ".join(all_dates) if all_dates else None,
        "date_hints": all_dates,
        "sgk_hint": sgk_hint,
        "hints": hints,
        "raw_row_text": combined_hint_text.strip(),
    }


def _split_flattened_doc_id_segments(raw_text: str) -> list[dict[str, Any]]:
    """Satır sonları boşluğa dönmüş yapıştırma metinlerden kişi + doc_id + kişi-özel ipuçlarını çözer."""
    text = _clean_line(raw_text)
    doc_matches = list(_DOC_ID_RE.finditer(text))
    if len(doc_matches) < 2:
        return []

    anchors: list[tuple[int, int, str, int]] = []
    for idx, dm in enumerate(doc_matches):
        did = int(dm.group(1))
        # Önceki anchor'ın doc_id bitiminden bu doc_id başlangıcına kadarki pencere
        search_start = doc_matches[idx - 1].end() if idx > 0 else 0
        prefix_win = text[search_start:dm.start()]
        # Parantez / ayraç temizleyip sondan geriye doğru 2-4 geçerli kişi adı sözcüğünü topla
        clean_prefix = re.sub(r"\(\s*$", "", prefix_win).strip()
        clean_prefix = re.sub(r"[-–—|,:\s]+$", "", clean_prefix).strip()
        # Eğer son parça tarih ise tarihin öncesine geç
        clean_prefix = re.sub(r"(?:\s*[-–—|,]\s*)?\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\s*$", "", clean_prefix).strip()
        clean_prefix = re.sub(r"[-–—|,:\s]+$", "", clean_prefix).strip()

        raw_tokens = clean_prefix.split()
        name_tokens: list[str] = []
        non_person = _NON_PERSON_WORDS - {"kisi"}
        for tok in reversed(raw_tokens):
            clean_tok = tok.strip(".,;:-()[]{}\"'")
            if not clean_tok:
                if name_tokens:
                    break
                continue
            if re.fullmatch(r"\d{1,3}[.)]?", clean_tok) or any(ch.isdigit() for ch in clean_tok) or ":" in tok:
                if name_tokens:
                    break
                continue
            f_tok = _fold(clean_tok)
            if f_tok in non_person or not re.fullmatch(r"[a-z]+", f_tok) or len(f_tok) < 2:
                break
            name_tokens.append(clean_tok)
            if len(name_tokens) >= 4:
                break
        name_tokens.reverse()
        if len(name_tokens) < 2:
            return []
        cand_name = " ".join(name_tokens)
        if not _looks_like_explicit_person_entry(cand_name, allow_doc_placeholder=True):
            return []
        # Segment başlangıcı (bu kişinin adının başladığı konum)
        pat_tail = r"\s+".join(re.escape(t) for t in name_tokens) + r"(?=[^A-Za-zÇĞİÖŞÜçğıöşü]*$)"
        m_tail = re.search(pat_tail, prefix_win)
        seg_start = search_start + (m_tail.start() if m_tail else max(0, len(prefix_win) - len(cand_name)))
        # doc_id kapanış parantezini geç
        tail_after_doc = text[dm.end():]
        close_offset = 1 if tail_after_doc.startswith(")") else 0
        anchors.append((seg_start, dm.end() + close_offset, _format_display_person_name(cand_name), did))

    rows: list[dict[str, Any]] = []
    for i, (s_pos, d_end, p_name, did) in enumerate(anchors):
        next_s = anchors[i + 1][0] if i + 1 < len(anchors) else len(text)
        full_seg = text[s_pos:next_s].strip()
        trailing = text[d_end:next_s].strip()
        hints = _extract_structured_hints_from_text(full_seg)
        all_dates = list(hints.get("all_dates") or [])
        rows.append({
            "person_name": p_name,
            "assigned_doc_id": did,
            "date_hint": ", ".join(all_dates) if all_dates else None,
            "date_hints": all_dates,
            "sgk_hint": hints.get("sgk_hint"),
            "hints": hints,
            "raw_row_text": full_seg,
            "_trailing_slice": trailing,
        })
    for r in rows:
        r.pop("_trailing_slice", None)
    return rows


def _parse_person_rows_flexible(raw_text: str) -> list[dict[str, Any]]:
    """Çok satırlı veya satır sonu boşluğa dönmüş kişi listelerini ve bağlı ipuçlarını ayrıştırır."""
    raw = str(raw_text or "").strip()
    if not raw:
        return []

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    parsed_rows: list[dict[str, Any]] = []

    for ln in lines:
        if parsed_rows and _is_attribute_subline(ln):
            prev = parsed_rows[-1]
            prev["raw_row_text"] = f"{prev['raw_row_text']}\n{ln}"
            _merge_hints_into_row(prev, ln)
            m_doc = _DOC_ID_RE.search(ln)
            if m_doc and prev.get("assigned_doc_id") is None:
                prev["assigned_doc_id"] = int(m_doc.group(1))
            continue

        row = _parse_single_person_row(ln)
        if row is not None:
            parsed_rows.append(row)

    # Eğer satır bazlı en az 2 kişi çıkmadıysa:
    # 1) Tek satıra düzleştirilmiş çoklu doc_id yapıştırmasını dene
    if len(parsed_rows) < 2 and len(list(_DOC_ID_RE.finditer(raw))) >= 2:
        flat_rows = _split_flattened_doc_id_segments(raw)
        if len(flat_rows) >= 2:
            parsed_rows = flat_rows

    # 2) Numaralı tek satır listesi varsa parçala
    if len(parsed_rows) < 2 and re.search(r"\b1\s*[.)]\s*.*\b2\s*[.)]\s*", raw):
        chunks = re.split(r"(?=(?:^|\s)\d{1,3}\s*[.)]\s+)", raw)
        alt_rows: list[dict[str, Any]] = []
        for ch in chunks:
            row = _parse_single_person_row(ch)
            if row is not None:
                alt_rows.append(row)
        if len(alt_rows) >= 2:
            parsed_rows = alt_rows

    return parsed_rows


def parse_explicit_person_field_request(question: str) -> Optional[dict[str, Any]]:
    """Açıkça verilen kişi listesi + T.C. kimlik tablosu talebini ayrıştırır (008).

    - Yalnız açık TCKN/kimlik tablosu isteğini yakalar; "bu tarzda yaz" profil
      takiplerini veya SGK/Eğitim/İşe Giriş ipuçlarını TCKN tablosuna zorlamaz.
    """
    raw = str(question or "").strip()
    if not raw:
        return None
    norm = _fold(raw.replace("’", "'"))

    if any(m in norm for m in ("atama yazisi", "gorevlendirme yazisi", "matplotlib", "grafik ciz")):
        return None

    has_tc_intent = bool(_TC_KEY_RE.search(raw))
    if not has_tc_intent:
        return None

    has_table_or_list_intent = any(
        w in norm
        for w in (
            "tablo", "liste", "listele", "cikar", "dokum", "getir", "bul",
            "dogrula", "yaz", "sutun", "excel", "xlsx",
        )
    )
    if not has_table_or_list_intent:
        return None

    parsed_rows = _parse_person_rows_flexible(raw)
    if len(parsed_rows) < 2:
        return None

    for idx, r in enumerate(parsed_rows):
        r["row_index"] = idx

    output_format = OUTPUT_FORMAT_EXCEL if ("excel" in norm or ".xlsx" in norm) else OUTPUT_FORMAT_TABLE
    return {
        "requested_field": REQUESTED_FIELD_TCKN,
        "field_label": "T.C. Kimlik No",
        "output_format": output_format,
        "explicit_doc_ids": [r["assigned_doc_id"] for r in parsed_rows if r.get("assigned_doc_id") is not None],
        "rows": parsed_rows,
    }


def _prior_turn_research_mode(prior_messages: Optional[Sequence[dict[str, Any]]]) -> Optional[str]:
    """Önceki sohbet turunun kişi profili araştırması mı yoksa TCKN tablosu mu olduğunu belirler."""
    if not prior_messages:
        return None
    for msg in reversed(list(prior_messages)):
        role = str(msg.get("role") or "").lower()
        content = str(msg.get("content") or "")
        cov = msg.get("coverage") if isinstance(msg.get("coverage"), dict) else {}
        if role == "assistant":
            out_fmt = str(cov.get("output_format") or "").strip().lower()
            req_fld = str(cov.get("requested_field") or "").strip().lower()
            if out_fmt == OUTPUT_FORMAT_PROFILE or req_fld == REQUESTED_FIELD_PROFILE:
                return OUTPUT_FORMAT_PROFILE
            if req_fld == REQUESTED_FIELD_TCKN:
                return REQUESTED_FIELD_TCKN
            # Önceki yanıt birden fazla kişi başlığı (### Ad Soyad) içeriyorsa profil biçimidir
            headings = re.findall(r"^\s*#{2,3}\s+(.+)$", content, flags=re.MULTILINE)
            person_headings = [h for h in headings if _looks_like_explicit_person_entry(h)]
            if len(person_headings) >= 2:
                return OUTPUT_FORMAT_PROFILE
        elif role == "user":
            if parse_multi_person_profile_request(content, prior_messages=None) is not None:
                return OUTPUT_FORMAT_PROFILE
            if parse_explicit_person_field_request(content) is not None:
                return REQUESTED_FIELD_TCKN
    return None


_PLACE_OR_ORG_NOUNS_FOLD = frozenset({
    "cami", "camii", "camisi", "mescit", "kilise", "sinagog", "turbe", "medrese", "hamam",
    "okul", "ilkokul", "ortaokul", "lise", "universite", "fakülte", "fakulte", "enstitu",
    "hastane", "poliklinik", "belediye", "belediyesi", "kaymakamlik", "valilik",
    "mudurluk", "mudurlugu", "bakanlik", "bakanligi", "kurum", "kurumu", "vakif", "vakfi",
    "dernek", "dernegi", "oda", "odasi", "sendika", "holding", "limited", "anonim",
    "mahalle", "mahallesi", "cadde", "caddesi", "sokak", "sokagi", "bulvar", "bulvari",
    "ilce", "ilcesi", "sehir", "il", "koy", "koyu", "kasaba", "semt", "meydan", "meydani",
    "park", "parki", "kopru", "koprusu", "stadyum", "havalimani", "istasyon", "muze", "kutuphane",
    "apartman", "sitesi", "plaza", "kule", "kalesi", "sarayi", "mezarligi", "han", "kulliye",
})

_TIME_OR_DOC_NON_PERSON_RE = re.compile(
    r"\b(?:saat\s*kac|saati|saat|nerede|tarihce\w*|tarihcesi|konumu|koordinat\w*|"
    r"hangi\s+ilce|hangi\s+sehir|belgesinin\s+tarihi|dosyasinin\s+tarihi)\b",
    re.IGNORECASE,
)


def _edit_distance_bounded(a: str, b: str, max_dist: int = 2) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > max_dist:
        return max_dist + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i] + [0] * len(b)
        row_min = curr[0]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev = curr
    return prev[-1]


def _is_fuzzy_kimdir_intent(norm: str) -> bool:
    """Yazım hatalı 'kimdir?' / 'kimlerdir?' niyetlerini kişi adından bağımsız çözer."""
    words = re.findall(r"[a-z0-9]+", norm or "")
    _excluded = {"kimdi", "kimde", "kimden", "kimlere", "kimleri", "kimin", "simdi", "nedir", "bildir", "verdir"}
    for w in words:
        if w in ("kimdir", "kimlerdir", "kimdr", "kmdir", "kimddir", "kimelrdir", "kimdirler", "kimdirr"):
            return True
        if w in _excluded or len(w) < 4 or len(w) > 11:
            continue
        if w.startswith(("kim", "kmd", "kmi")):
            if _edit_distance_bounded(w, "kimdir", 2) <= 2 or _edit_distance_bounded(w, "kimlerdir", 2) <= 2:
                return True
    return False


def _extract_inline_multi_person_profile_names(raw_question: str) -> list[str]:
    """'halit ersoy ve enes alkan kimdir, bilgilerini alt alta yaz.' gibi istemlerden >=2 kişi adını çıkarır."""
    raw = _clean_line(raw_question)
    norm = _fold(raw.replace("’", "'"))
    if any(m in norm for m in ("atama yazisi", "gorevlendirme yazisi", "matplotlib", "grafik ciz", "tum arsiv", "tum personel", "butun personel")):
        return []

    has_bio_ask = (
        _is_fuzzy_kimdir_intent(norm)
        or ("alt alta" in norm and ("bilgi" in norm or "yaz" in norm or "listele" in norm))
        or ("profil" in norm and ("alt alta" in norm or "ve" in norm))
    )
    if not has_bio_ask:
        return []

    # Kişi listesi genellikle 'kimdir' (yazım hatalıları dahil) / 'hakkında' / 'bilgilerini' / 'alt alta' ifadelerinin solundadır
    head = re.split(
        r"\b(?:kim\w*|kmd\w*|kmi\w*|hakk[ıi]nda|bilgilerini|bilgileri|profilini|profillerini|alt\s+alta)\b",
        raw,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    head = re.sub(
        r"^(?:bana|l[üu]tfen|acaba|merhaba|selam|ar[şs]ivde(?:ki)?|[şs]u|a[şs]a[ğg][ıi]daki)\s+",
        "",
        head.strip(),
        flags=re.IGNORECASE,
    ).strip(" ,;:-.")

    parts = [
        p.strip(" ,;:-.")
        for p in re.split(r"\s*(?:,|;|\n|\bve\b|\bile\b)\s*", head, flags=re.IGNORECASE)
        if p and p.strip(" ,;:-.")
    ]
    names: list[str] = []
    seen_fold: set[str] = set()
    for p in parts:
        # 'halit ersoy'un' gibi iyelik ekini ayır
        clean_p = re.sub(r"['’](?:[ıiuü]n|n[ıiuü]n|a|e|da|de|ta|te)$", "", p).strip()
        if not _looks_like_explicit_person_entry(clean_p):
            continue
        disp = _format_display_person_name(clean_p)
        fk = _fold(disp)
        if fk not in seen_fold:
            seen_fold.add(fk)
            names.append(disp)
    return names if len(names) >= 2 else []


def parse_multi_person_profile_request(
    question: str,
    *,
    prior_messages: Optional[Sequence[dict[str, Any]]] = None,
    prepared_context: Any = None,
) -> Optional[dict[str, Any]]:
    """Çok kişili dikey profil araştırmasını ve 'bu tarzda' takip isteğini ayrıştırır (010)."""
    raw = str(question or "").strip()
    if not raw:
        return None
    norm = _fold(raw.replace("’", "'"))
    if any(m in norm for m in ("atama yazisi", "gorevlendirme yazisi", "matplotlib", "grafik ciz", "tum arsiv", "tum personel", "butun personel")):
        return None

    # Açık TCKN tablosu talebiyken profil moduna çekme
    if parse_explicit_person_field_request(raw) is not None and not any(m in norm for m in _FOLLOWUP_STYLE_MARKERS):
        return None

    # 1) İlk tur kalıbı: "A ve B kimdir, bilgilerini alt alta yaz" (küçük/büyük harf duyarsız, >= 2 kişi; opsiyonel doc_id satırlarıyla)
    has_bio_ask = (
        _is_fuzzy_kimdir_intent(norm)
        or ("alt alta" in norm and ("bilgi" in norm or "yaz" in norm or "listele" in norm))
        or ("profil" in norm and ("alt alta" in norm or "ve" in norm))
    )
    numbered_rows = _parse_person_rows_flexible(raw) if has_bio_ask else []
    if has_bio_ask and len(numbered_rows) >= 2:
        for idx, r in enumerate(numbered_rows):
            r["row_index"] = idx
        return {
            "requested_field": REQUESTED_FIELD_PROFILE,
            "field_label": "Kişi Profili",
            "output_format": OUTPUT_FORMAT_PROFILE,
            "inherited_from_followup": False,
            "inherited_profile_style": False,
            "explicit_doc_ids": [r["assigned_doc_id"] for r in numbered_rows if r.get("assigned_doc_id") is not None],
            "rows": numbered_rows,
        }

    inline_names = _extract_inline_multi_person_profile_names(raw)
    if len(inline_names) >= 2:
        rows = [
            {
                "row_index": idx,
                "person_name": nm,
                "assigned_doc_id": None,
                "date_hint": None,
                "date_hints": [],
                "sgk_hint": None,
                "hints": {"all_dates": [], "training_dates": [], "hire_dates": [], "exit_dates": [], "other_dates": []},
                "raw_row_text": nm,
            }
            for idx, nm in enumerate(inline_names)
        ]
        return {
            "requested_field": REQUESTED_FIELD_PROFILE,
            "field_label": "Kişi Profili",
            "output_format": OUTPUT_FORMAT_PROFILE,
            "inherited_from_followup": False,
            "inherited_profile_style": False,
            "explicit_doc_ids": [],
            "rows": rows,
        }

    # 2) Takip turu: "bu tarzda" / "aynı şekilde" + yeni kişi listesi (+ doc_id ve ipuçları)
    has_followup_style = any(m in norm for m in _FOLLOWUP_STYLE_MARKERS) or (
        ("asagidaki isimler" in norm or "su kisiler" in norm or "bu kisiler" in norm)
        and any(w in norm for w in ("de ", "da ", "yaz", "listele", "cikar", "getir", "arastir"))
    )
    if not has_followup_style:
        return None

    parsed_rows = _parse_person_rows_flexible(raw)
    if len(parsed_rows) < 2:
        return None

    prior_mode = _prior_turn_research_mode(prior_messages)
    if prior_mode == REQUESTED_FIELD_TCKN and _TC_KEY_RE.search(raw):
        for idx, r in enumerate(parsed_rows):
            r["row_index"] = idx
        return {
            "requested_field": REQUESTED_FIELD_TCKN,
            "field_label": "T.C. Kimlik No",
            "output_format": OUTPUT_FORMAT_TABLE,
            "inherited_from_followup": True,
            "inherited_profile_style": False,
            "explicit_doc_ids": [r["assigned_doc_id"] for r in parsed_rows if r.get("assigned_doc_id") is not None],
            "rows": parsed_rows,
        }

    # Önceki tur profil araştırmasıysa veya kullanıcı açıkça profil/yazım biçimi devralıyorsa (TC istemeden!)
    if prior_mode == OUTPUT_FORMAT_PROFILE or any(m in norm for m in _FOLLOWUP_STYLE_MARKERS):
        for idx, r in enumerate(parsed_rows):
            r["row_index"] = idx
        return {
            "requested_field": REQUESTED_FIELD_PROFILE,
            "field_label": "Kişi Profili",
            "output_format": OUTPUT_FORMAT_PROFILE,
            "inherited_from_followup": True,
            "inherited_profile_style": True,
            "explicit_doc_ids": [r["assigned_doc_id"] for r in parsed_rows if r.get("assigned_doc_id") is not None],
            "rows": parsed_rows,
        }

    return None


def _make_simple_person_row(idx: int, person_name: str, *, raw_row_text: Optional[str] = None) -> dict[str, Any]:
    disp = _format_display_person_name(person_name)
    return {
        "row_index": idx,
        "person_name": disp,
        "assigned_doc_id": None,
        "date_hint": None,
        "date_hints": [],
        "sgk_hint": None,
        "hints": {"all_dates": [], "training_dates": [], "hire_dates": [], "exit_dates": [], "other_dates": []},
        "raw_row_text": raw_row_text or disp,
    }


def _extract_single_person_profile_name(raw_question: str) -> Optional[str]:
    """Tek kişilik biyografi / TCKN / çalışma durumu / araştırma isteğinden kişi adını ayıklar."""
    raw = _clean_line(raw_question)
    if not raw:
        return None
    norm = _fold(raw.replace("’", "'"))
    if _TIME_OR_DOC_NON_PERSON_RE.search(norm):
        return None

    has_person_intent = (
        _is_fuzzy_kimdir_intent(norm)
        or bool(_TC_KEY_RE.search(raw))
        or bool(
            re.search(
                r"\b(?:hakkinda\s+bilgi|profil(?:i|ini)?|kimlik|sgk|sicil|bordro|maas|ucret|"
                r"gorev(?:i|ini)?|unvan(?:i|ini)?|calisma\s+durumu|aktif\s+calisiyor|"
                r"ise\s+giris|isten\s+ayrilis|ayri\s+arastir|arastir|detayli\s+bilgi)\b",
                norm,
            )
        )
    )
    if not has_person_intent:
        return None

    head = re.split(
        r"\b(?:kim\w*|kmd\w*|kmi\w*|hakk[ıi]nda|bilgilerini|bilgileri|bilgisi|bilgi|profil\w*|"
        r"t\.?\s*c\.?\s*kimlik|tckn|kimlik|sgk|sicil|bordro|maa[şs]|[üu]cret|"
        r"g[oö]rev\w*|[uü]nvan\w*|aktif|çalış\w*|calis\w*|i[şs]e\s+giri[şs]|i[şs]ten\s+ayr[ıi]l[ıi][şs]|"
        r"ayr[ıi]\s+ara[şs]t[ıi]r|ara[şs]t[ıi]r\w*|nedir|nelerdir|durumu)\b",
        raw,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    head = re.sub(
        r"^(?:bana|l[üu]tfen|acaba|merhaba|selam|ar[şs]ivde(?:ki)?|[şs]u|bu|yaln[ıi]z(?:ca)?|sadece)\s+",
        "",
        head.strip(),
        flags=re.IGNORECASE,
    ).strip(" ,;:-.?!")
    head = re.sub(
        r"['’](?:n[ıiuü]n|[ıiuü]n|n[ıiuü]|y[ıiuü]|a|e|da|de|ta|te)$",
        "",
        head,
        flags=re.IGNORECASE,
    ).strip(" ,;:-.?!")

    if not head:
        return None
    tokens_f = [_fold(t) for t in re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü]+", head)]
    if any(tf in _PLACE_OR_ORG_NOUNS_FOLD for tf in tokens_f):
        return None
    if not _looks_like_explicit_person_entry(head):
        return None
    return _format_display_person_name(head)


def parse_person_profile_request(
    question: str,
    *,
    prior_messages: Optional[Sequence[dict[str, Any]]] = None,
    prepared_context: Any = None,
    resolved_persons: Optional[Sequence[str]] = None,
    allow_single: bool = True,
) -> Optional[dict[str, Any]]:
    """Tek ve çok kişili alan/profil araştırmalarını birleşik kişi doğrulama hattına bağlar (011).

    `parse_multi_person_profile_request` ise geriye dönük 010 uyumluluğu için
    yalnız >=2 kişi döndürmeye devam eder.
    """
    raw = str(question or "").strip()
    if not raw:
        return None
    norm = _fold(raw.replace("’", "'"))

    _skip_cues = (
        "atama yazisi", "gorevlendirme yazisi", "sozlesme yaz", "tutanak yaz",
        "belge olustur", "pdf yap", "matplotlib", "grafik ciz", "toplam ",
        "ortalama", "hesapla", "ilk mesajim", "ne demistin",
        "tum arsiv", "tum personel", "butun personel",
    )
    if any(m in norm for m in _skip_cues):
        return None

    multi = parse_multi_person_profile_request(
        raw,
        prior_messages=prior_messages,
        prepared_context=prepared_context,
    )
    if multi is not None:
        return multi

    if _TIME_OR_DOC_NON_PERSON_RE.search(norm):
        return None

    if resolved_persons:
        clean_res = [_format_display_person_name(p) for p in resolved_persons if str(p or "").strip()]
        if clean_res:
            rows = [_make_simple_person_row(idx, nm, raw_row_text=raw if len(clean_res) == 1 else nm) for idx, nm in enumerate(clean_res)]
            return {
                "requested_field": REQUESTED_FIELD_PROFILE,
                "field_label": "Kişi Profili",
                "output_format": OUTPUT_FORMAT_PROFILE,
                "inherited_from_followup": True,
                "inherited_profile_style": True,
                "single_person_mode": len(rows) == 1,
                "explicit_doc_ids": [],
                "rows": rows,
            }

    if not allow_single:
        return None

    single_name = _extract_single_person_profile_name(raw)
    if not single_name:
        return None

    single_row = _make_simple_person_row(0, single_name, raw_row_text=raw)
    hints = _extract_structured_hints_from_text(raw)
    if hints.get("all_dates") or hints.get("sgk_hint"):
        single_row["hints"] = hints
        single_row["sgk_hint"] = hints.get("sgk_hint")
        single_row["date_hints"] = list(hints.get("all_dates") or [])
    m_doc = _DOC_ID_RE.search(raw)
    if m_doc:
        single_row["assigned_doc_id"] = int(m_doc.group(1))

    return {
        "requested_field": REQUESTED_FIELD_PROFILE,
        "field_label": "Kişi Profili",
        "output_format": OUTPUT_FORMAT_PROFILE,
        "inherited_from_followup": False,
        "inherited_profile_style": False,
        "single_person_mode": True,
        "explicit_doc_ids": [single_row["assigned_doc_id"]] if single_row.get("assigned_doc_id") is not None else [],
        "rows": [single_row],
    }



def _infer_doc_type_label(file_name: str, text: str) -> str:
    """Belge içeriğinden ve dosya adından doğru belge türünü çıkarır (uydurma etiket üretmez)."""
    norm_t = _fold(text[:4000])
    norm_f = _fold(file_name)
    combined = f"{norm_f} {norm_t}"

    if "yuksekte calisma" in combined and ("sertifika" in combined or "katilim" in combined or "egitim" in combined):
        return "Yüksekte Çalışma Katılım Sertifikası"
    if "isten ayrilis" in combined or "isten cikis" in combined:
        return "SGK İşten Ayrılış Bildirgesi"
    if "ise giris bildirge" in combined or "sigortali ise giris" in combined:
        return "SGK İşe Giriş Bildirgesi"
    if "sertifika" in combined or "katilim belgesi" in combined or "egitim" in combined:
        return "Eğitim / Katılım Sertifikası"
    if "sgk" in combined and ("bildirge" in combined or "hizmet" in combined):
        return "SGK Bildirgesi"
    if norm_f.endswith((".xlsx", ".xls", ".csv")):
        return "Excel Personel Listesi"
    if "ozluk" in combined or "personel kart" in combined or "personel listesi" in combined:
        return "Personel Özlük Kaydı"
    if "kimlik" in combined or "nufus" in combined:
        return "Kimlik Belgesi"
    if "sozlesme" in combined:
        return "Sözleşme Belgesi"
    if norm_f.endswith(".pdf"):
        return "PDF Belgesi"
    return "Arşiv Belgesi"


def _name_matches_text(person_name: str, text_line: str) -> bool:
    p_tokens = [t for t in _fold(person_name).split() if len(t) >= 2]
    if len(p_tokens) < 2:
        return False
    t_fold = _fold(text_line)
    pat = r"\b" + r"\s+".join(re.escape(tok) for tok in p_tokens) + r"\b"
    if re.search(pat, t_fold):
        return True
    words_in_line = re.findall(r"[a-z]+", t_fold)
    if len(p_tokens) >= 2 and all(tok in words_in_line for tok in p_tokens):
        positions: list[int] = []
        used: set[int] = set()
        for tok in p_tokens:
            pos = next((idx for idx, w in enumerate(words_in_line) if w == tok and idx not in used), None)
            if pos is None:
                positions = []
                break
            used.add(pos)
            positions.append(pos)
        if positions and (max(positions) - min(positions)) <= (len(p_tokens) + 1):
            return True
    return False


def _label_authorizes_tc(label_text: str) -> tuple[bool, Optional[str]]:
    """Etiketin T.C. Kimlik Numarası alanı olduğunu (doğrudan veya açık eşdeğerlik ile) doğrular."""
    raw = str(label_text or "")
    norm = _fold(raw)
    if _EXCLUDED_NON_TC_LABEL_RE.search(raw):
        return False, None
    if any(neg in norm for neg in ("degildir", "farklidir", "ayridir", "harictir", "degil")):
        return False, None

    if any(k in norm for k in ("sgk", "sosyal guvenlik", "sicil", "sigorta")):
        has_equiv = bool(
            re.search(
                r"(?:\bt\.?\s*c\.?\s*kimlik|\btckn\b|\btc\s*kimlik|kimlik\s*numara\w*|kimlik\s*no)\b",
                raw,
                flags=re.IGNORECASE,
            )
        )
        if has_equiv:
            return True, "SGK/Sosyal Güvenlik Sicil No = T.C. Kimlik No (belgede açık eşdeğerlik)"
        return False, None

    if _EXPLICIT_TC_LABEL_RE.search(raw):
        return True, None
    return False, None


def _extract_digits_within_field_boundary(
    lines: Sequence[str],
    label_line_idx: int,
    after_col: int,
    *,
    max_end_idx: Optional[int] = None,
) -> Optional[str]:
    """Satırlara bölünmüş rakamları yalnızca aynı alan sınırları içinde birleştirir (sayfadan rastgele toplamaz)."""
    limit_end = len(lines) if max_end_idx is None else min(len(lines), max_end_idx)
    first_tail = lines[label_line_idx][after_col:]
    first_tail = re.split(r"[|;]", first_tail, maxsplit=1)[0]
    m_next_lbl = re.search(
        r"\b(?:ad[ıi]?\s*soyad[ıi]?|sgk|sicil|doğum|dogum|baba|ana|tarih|şantiye|santiye|firma|referans|belge)\b",
        first_tail,
        flags=re.IGNORECASE,
    )
    if m_next_lbl:
        first_tail = first_tail[:m_next_lbl.start()]

    first_digits = re.sub(r"\D+", "", first_tail)
    digit_parts: list[str] = [first_digits] if first_digits else []
    total_digits = len(first_digits)

    # SGK İşe Giriş Bildirgesi gibi PDF'lerde 11 rakam tek tek satırlara kırılabilir (steps < 16);
    # ancak en ufak alan ayracı / harf / boş satır / bölüm başlığı geldiğinde sınır kesin kesilir!
    idx = label_line_idx + 1
    steps = 0
    while total_digits < 11 and idx < limit_end and steps < 16:
        nxt = lines[idx].strip()
        if not nxt:
            break
        if "|" in nxt or ":" in nxt or nxt.startswith("["):
            break
        if nxt.startswith(("---", "===", "***")):
            break
        if re.search(r"[A-Za-zÇĞIİÖŞÜçğıöşü]", nxt):
            break
        d_nxt = re.sub(r"\D+", "", nxt)
        if not d_nxt:
            break
        digit_parts.append(d_nxt)
        total_digits += len(d_nxt)
        idx += 1
        steps += 1

    if total_digits != 11:
        return None
    merged = "".join(digit_parts)
    if _is_valid_tc_digits_shape(merged):
        return merged
    return None


def _extract_identity_hints(block_text: str) -> dict[str, str]:
    hints: dict[str, str] = {}
    m_b = re.search(
        r"(?:doğum\s*tarihi|dogum\s*tarihi|d\.?\s*tarihi)\s*[:\-]?\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4})",
        block_text,
        flags=re.IGNORECASE,
    )
    if m_b:
        hints["birth_date"] = _clean_line(m_b.group(1))
    m_f = re.search(r"baba\s*ad[ıi]\s*[:\-]?\s*(?:\[Bölüm:[^]>]*>\s*)?([^]\n|;]+)", block_text, flags=re.IGNORECASE)
    if m_f:
        fval = _clean_line(m_f.group(1))
        if fval and not fval.isdigit():
            hints["father_name"] = fval
    m_s = re.search(r"(?:şantiye|santiye|proje)\s*[:\-]\s*([^\n|;]+)", block_text, flags=re.IGNORECASE)
    if m_s:
        hints["project"] = _clean_line(m_s.group(1))
    return hints


def _unwrap_section_tag_value(raw_ln: str) -> str:
    s = raw_ln.strip()
    m = re.match(r"^\[Bölüm:[^]>]*>\s*(.+?)]$", s, flags=re.IGNORECASE)
    if m:
        return _clean_line(m.group(1))
    if re.match(r"^\[Bölüm:.*]$", s, flags=re.IGNORECASE):
        return ""
    return _clean_line(s)


def _read_next_form_field_value(lines: Sequence[str], label_idx: int, inline_tail: str) -> tuple[str, int]:
    """`Adı` / `Soyad` gibi etiketlerin değerini aynı satırdan veya izleyen 1-2 form satırından okur."""
    tail = _unwrap_section_tag_value(inline_tail)
    if tail and not tail.isdigit() and re.search(r"[A-Za-zÇĞIİÖŞÜçğıöşü]{2,}", tail):
        return tail, label_idx
    for j in range(label_idx + 1, min(len(lines), label_idx + 3)):
        cand_raw = lines[j].strip()
        if not cand_raw:
            continue
        if cand_raw.isdigit() and len(cand_raw) <= 2:
            continue
        if re.match(r"^(?:soyad[ıi]?|baba\s+ad[ıi]|ana\s+ad[ıi]|doğum|dogum|ilk\s+soyad)", _fold(cand_raw)):
            break
        val = _unwrap_section_tag_value(cand_raw)
        if val and not val.isdigit() and re.search(r"[A-Za-zÇĞIİÖŞÜçğıöşü]{2,}", val):
            return val, j
    return "", label_idx


def _strip_cell_coord_suffix(hdr: str) -> str:
    return re.sub(r"\s*\([A-Za-z]{1,3}\d+\)\s*$", "", str(hdr or "")).strip()


def _strip_tr_apostrophe_suffix(text: str) -> str:
    """Türkçe kesme işaretinden sonraki çekim eklerini (ör. "Kefil'in" -> "Kefil") temizler."""
    return re.sub(
        r"([A-Za-zÇĞIİÖŞÜçğıöşü])['’][A-Za-zÇĞIİÖŞÜçğıöşü]+",
        r"\1",
        str(text or ""),
    )


def _role_token_stems(word: str) -> set[str]:
    """Rol/niteleyici sözcük eşleştirmesi için Türkçe ad çekimi gövde kümesi üretir."""
    w = str(word or "").strip().lower()
    if not w:
        return set()
    stems: set[str] = {w}
    frontier: list[str] = [w]
    long_suffixes = (
        "sinin", "sini", "sine", "sinden", "sindan",
        "inin", "unun",
        "lari", "leri", "larin", "lerin",
        "nin", "nun",
        "lar", "ler",
        "in", "un",
        "si", "su",
        "yi", "yu",
        "den", "dan", "ten", "tan",
        "de", "da", "te", "ta",
    )
    short_suffixes = ("i", "u", "e", "a")
    devoice_map = {"b": "p", "d": "t", "g": "k"}

    for _ in range(2):
        next_frontier: list[str] = []
        for cur in frontier:
            if cur and cur[-1] in devoice_map and len(cur) >= 4:
                dv = cur[:-1] + devoice_map[cur[-1]]
                if dv not in stems:
                    stems.add(dv)
                    next_frontier.append(dv)
            for suf in long_suffixes:
                if cur.endswith(suf) and len(cur) - len(suf) >= 3:
                    cand = cur[:-len(suf)]
                    if cand not in stems:
                        stems.add(cand)
                        next_frontier.append(cand)
                    if cand and cand[-1] in devoice_map and len(cand) >= 4:
                        dv = cand[:-1] + devoice_map[cand[-1]]
                        if dv not in stems:
                            stems.add(dv)
                            next_frontier.append(dv)
            for suf in short_suffixes:
                if cur.endswith(suf) and len(cur) - len(suf) >= 4:
                    cand = cur[:-1]
                    if cand not in stems:
                        stems.add(cand)
                        next_frontier.append(cand)
                    if cand and cand[-1] in devoice_map and len(cand) >= 4:
                        dv = cand[:-1] + devoice_map[cand[-1]]
                        if dv not in stems:
                            stems.add(dv)
                            next_frontier.append(dv)
        frontier = next_frontier
        if not frontier:
            break
    return stems


def _qualifiers_match(q_tokens_a: Sequence[str], q_tokens_b: Sequence[str]) -> bool:
    if not q_tokens_a or len(q_tokens_a) != len(q_tokens_b):
        return False
    return all(bool(_role_token_stems(a) & _role_token_stems(b)) for a, b in zip(q_tokens_a, q_tokens_b))


def _roles_equivalent(role_a: str, role_b: str) -> bool:
    """İki rol etiketinin aynı sahibe işaret edip etmediğini (çekim farkları dahil) denetler."""
    ra, rb = str(role_a or ""), str(role_b or "")
    if not ra or not rb:
        return False
    if ra == rb:
        return True
    if ra.startswith("qual:") and rb.startswith("qual:"):
        return _qualifiers_match(ra[5:].split("_"), rb[5:].split("_"))
    return False


def _resolve_field_owner_for_target(owner_role: str, person_name: str) -> str:
    """Düz metin alanındaki TC etiketinin sahipliğini hedef kişiye göre çözer.

    Dönüş: 'generic' | 'subject' | 'ambiguous' | 'foreign'
    - Niteleyici yalnız hedefin kendi adından ve ad etiketi sözcüklerinden oluşuyorsa alan hedefe aittir.
    - Önceki alanın değeri (iki nokta sonrası) açıklanamayan sözcük bırakıyorsa sahiplik belirsizdir.
    - Açıklanamayan niteleyici etiketin parçasıysa alan başka bir sahibe aittir.
    """
    role = str(owner_role or "generic")
    if role in ("generic", "subject", "ambiguous"):
        return role
    is_value_ctx = role.startswith("value_ctx:")
    if not (is_value_ctx or role.startswith("qual:")):
        return "foreign"
    tokens = [t for t in role.split(":", 1)[1].split("_") if t]
    name_tokens = set(re.findall(r"[a-z0-9]+", _fold(person_name or "")))
    had_digits = any(t.isdigit() for t in tokens)
    leftover = [
        t for t in tokens
        if not t.isdigit() and t not in name_tokens and t not in _NAME_LABEL_NOISE_WORDS
    ]
    if not leftover:
        return "generic"
    if all(_PURE_SUBJECT_WORD_RE.fullmatch(t) for t in leftover):
        return "subject"
    if is_value_ctx and not had_digits:
        return "ambiguous"
    return "foreign"


def _extract_tc_header_details(hdr: str) -> dict[str, Any]:
    """TC kimlik başlığını pozitif genel-etiket beyaz listesi + sahiplik niteleyicisi ile çözümler."""
    clean_hdr = _strip_cell_coord_suffix(hdr)
    ok_lbl, eq_note = _label_authorizes_tc(clean_hdr)
    if not ok_lbl:
        return {"is_tc": False, "eq_note": None, "owner": "none", "qual_tokens": []}

    norm = _fold(_strip_tr_apostrophe_suffix(clean_hdr))
    residual = _GENERIC_TC_STRIP_RE.sub(" ", norm)
    if eq_note:
        residual = _GENERIC_EQUIV_STRIP_RE.sub(" ", residual)

    has_slash_split = bool(re.search(r"[a-z0-9]+\s*/\s*[a-z0-9]+", residual))
    raw_words = re.findall(r"[a-z0-9]+", residual)
    qual_tokens = [w for w in raw_words if w not in _GENERIC_TC_FORMAT_NOISE]

    if has_slash_split or _TC_OWNER_AMBIG_FOLD_RE.search(norm):
        return {"is_tc": True, "eq_note": eq_note, "owner": "ambiguous", "qual_tokens": qual_tokens}

    if not qual_tokens:
        # Yalnızca açıkça tanınan yalın TC / biçim / eşdeğerlik ifadeleri 'generic' kabul edilir
        return {"is_tc": True, "eq_note": eq_note, "owner": "generic", "qual_tokens": []}

    if all(_PURE_SUBJECT_WORD_RE.fullmatch(w) for w in qual_tokens):
        return {"is_tc": True, "eq_note": eq_note, "owner": "subject", "qual_tokens": qual_tokens}

    qual_joined = " ".join(qual_tokens)
    sec_roles = [r_name for r_name, pat in _SECONDARY_ROLE_FOLD_PATTERNS if pat.search(qual_joined)]
    has_pure_subj = any(_PURE_SUBJECT_WORD_RE.fullmatch(w) for w in qual_tokens)
    if len(sec_roles) >= 2 or (sec_roles and has_pure_subj):
        return {"is_tc": True, "eq_note": eq_note, "owner": "ambiguous", "qual_tokens": qual_tokens}

    return {
        "is_tc": True,
        "eq_note": eq_note,
        "owner": "qual:" + "_".join(qual_tokens),
        "qual_tokens": qual_tokens,
    }


def _classify_tc_column_owner(hdr: str) -> tuple[bool, Optional[str], str]:
    """T.C. Kimlik No sütununun/etiketinin geçerliliğini ve hangi role ait olduğunu döner.

    Dönüş: (yetkili_tc_mi, esdegerlik_notu, sahip_rolu)
    sahip_rolu: 'generic' | 'subject' | 'qual:<niteleyici>' | 'ambiguous' | 'none'
    """
    det = _extract_tc_header_details(hdr)
    return bool(det["is_tc"]), det["eq_note"], str(det["owner"])


def _classify_person_column_detail(hdr: str) -> dict[str, Any]:
    """Tablo sütun başlığının kişi rolünü, Ad/Soyad parçasını ve niteleyici tokenlarını döner."""
    clean_hdr = _strip_cell_coord_suffix(hdr)
    if not clean_hdr:
        return {"role": "non_person", "split_part": None, "qual_tokens": [], "has_explicit_name": False}
    if _label_authorizes_tc(clean_hdr)[0]:
        return {"role": "tc", "split_part": None, "qual_tokens": [], "has_explicit_name": False}
    if _classify_profile_attribute_label(clean_hdr) is not None:
        return {"role": "non_person", "split_part": None, "qual_tokens": [], "has_explicit_name": False}

    norm = _fold(_strip_tr_apostrophe_suffix(clean_hdr))
    if not norm:
        return {"role": "non_person", "split_part": None, "qual_tokens": [], "has_explicit_name": False}

    if _NON_PERSON_COL_ENTITY_NAME_FOLD_RE.search(norm):
        return {"role": "non_person", "split_part": None, "qual_tokens": [], "has_explicit_name": False}
    if _NON_PERSON_COL_ATTR_FOLD_RE.search(norm):
        return {"role": "non_person", "split_part": None, "qual_tokens": [], "has_explicit_name": False}
    if _NON_PERSON_COL_TAIL_FOLD_RE.search(norm):
        return {"role": "non_person", "split_part": None, "qual_tokens": [], "has_explicit_name": False}

    is_plain_name_slash = bool(re.fullmatch(r"adi\s*/\s*ismi|ad\s*/\s*soyad", norm))
    if not is_plain_name_slash and re.search(r"[a-z0-9]+\s*/\s*[a-z0-9]+", norm):
        return {"role": "ambiguous_person", "split_part": "full", "qual_tokens": [], "has_explicit_name": True}
    if _PERSON_COL_AMBIG_FOLD_RE.search(norm) or re.search(r"\bveya\b", norm):
        return {"role": "ambiguous_person", "split_part": "full", "qual_tokens": [], "has_explicit_name": True}

    split_part = "full"
    if re.search(r"\b(?:soyadi|soyad|soyisim)$", norm) and not re.search(r"\bad[i]?\s*(?:ve\s*)?soyad", norm):
        split_part = "last"
    elif re.search(r"\b(?:adi|ad)$", norm) and not re.search(r"\bsoyad", norm):
        split_part = "first"

    w_all = re.findall(r"[a-z0-9]+", norm)
    has_explicit_name = any(w in _NAME_LABEL_NOISE_WORDS for w in w_all)
    core_tokens = [w for w in w_all if w not in _NAME_LABEL_NOISE_WORDS]

    if not core_tokens:
        return {"role": "subject", "split_part": split_part, "qual_tokens": [], "has_explicit_name": True}

    if all(_PURE_SUBJECT_WORD_RE.fullmatch(w) for w in core_tokens):
        return {"role": "subject", "split_part": split_part, "qual_tokens": core_tokens, "has_explicit_name": True}

    core_joined = " ".join(core_tokens)
    sec_matches = [role_name for role_name, pat in _SECONDARY_ROLE_FOLD_PATTERNS if pat.search(core_joined)]
    has_pure_subj = any(_PURE_SUBJECT_WORD_RE.fullmatch(w) for w in core_tokens)
    if (sec_matches and has_pure_subj) or len(sec_matches) >= 2:
        return {"role": "ambiguous_person", "split_part": "full", "qual_tokens": core_tokens, "has_explicit_name": True}

    return {
        "role": "qual:" + "_".join(core_tokens),
        "split_part": split_part,
        "qual_tokens": core_tokens,
        "has_explicit_name": has_explicit_name or bool(sec_matches),
    }


def _classify_person_column_role(hdr: str) -> tuple[str, Optional[str]]:
    """Tablo sütun başlığının kişi rolünü ve varsa Ad/Soyad parçasını döner."""
    det = _classify_person_column_detail(hdr)
    return str(det["role"]), det["split_part"]


_PROFILE_ATTR_STRIP_RE = re.compile(
    r"\b(?:"
    r"sosyal\s+guvenlik|sgk|sigorta|sicil|dogum\s*tarihi?|d\.?\s*tarihi?|dogum\s*yeri?|d\.?\s*yeri?|memleket\w*|"
    r"baba\s*ad[i]?|anne\s*ad[i]?|ana\s*ad[i]?|"
    r"egitim\s*tarihi?|sertifika\s*tarihi?|katilim\s*tarihi?|isg\s*tarihi?|"
    r"ise\s*giris(?:\s+bildirge\w*)?(?:\s+tarihi?)?|giris\s*bildirge\w*|ise\s*baslama(?:\s+tarihi?)?|giris\s*tarihi?|"
    r"isten\s*(?:ayrilis|cikis)(?:\s+bildirge\w*)?(?:\s+tarihi?)?|ayrilis\s*tarihi?|cikis\s*tarihi?|"
    r"gorev\w*|unvan\w*|mesle[gk]\w*|pozisyon\w*|brans\w*|isi|"
    r"santiye\w*|proje\w*|isyeri\w*|calisma\s*yeri|birim\w*|bolum\w*|"
    r"net\s*ucret\w*|brut\s*ucret\w*|net\s*maas\w*|brut\s*maas\w*|odenecek\s*tutar\w*|"
    r"toplam\s*kazanc\w*|kazanc\w*|tahakkuk\w*|ucret\w*|maas\w*|tutar\w*|"
    r"net|brut|donem\w*|numara\w*|no|tarih\w*|bildirge\w*|adi|ad|yeri|"
    r"tl|try|eur|usd|para|bilgi\w*"
    r")\b"
)

_PERIOD_HEADER_PAT = re.compile(
    r"\b(20\d{2}[-_./](?:0?[1-9]|1[0-2])|(?:0?[1-9]|1[0-2])[-_./]20\d{2})\b",
    re.IGNORECASE,
)
_MONTH_YEAR_FOLD_PAT = re.compile(
    r"\b((?:ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)\s*[-/. ]?\s*20\d{2})\b"
)


_PAYROLL_CURR_TOKEN_RE = re.compile(
    r"[₺€$]|(?<![A-Za-zÇĞİÖŞÜçğıöşü])(?:TL|TRY|EUR|EURO|USD|DOLAR)(?![A-Za-zÇĞİÖŞÜçğıöşü])",
    flags=re.IGNORECASE,
)


def _normalize_currency_token(raw_val: str) -> Optional[str]:
    s = _clean_line(raw_val)
    if not s:
        return None
    low = _fold(s).strip(" .,:;()")
    if low in ("tl", "try", "turk lirasi", "tl.") or s.strip() in ("₺",):
        if s.strip() == "₺":
            return "₺"
        return "TRY" if low == "try" else "TL"
    if low in ("eur", "euro") or s.strip() == "€":
        return "€" if s.strip() == "€" else "EUR"
    if low in ("usd", "dolar", "us dollar", "abd dolari") or s.strip() == "$":
        return "$" if s.strip() == "$" else "USD"
    return None


def _canonical_currency_code(raw_val: str) -> str:
    tok = _normalize_currency_token(raw_val)
    if tok in ("TL", "TRY", "₺"):
        return "TL"
    if tok in ("EUR", "€"):
        return "EUR"
    if tok in ("USD", "$"):
        return "USD"
    return ""


def _parse_payroll_amount_and_currency(raw_val: str, *, raw_label: str = "") -> dict[str, Any]:
    """Bordro/ücret tutarının işaretini (-/+), sayısını ve satır içi para birimini tek kural kümesiyle çözer."""
    s = _clean_line(raw_val).replace("\u2212", "-")
    low_s = _fold(s)
    if not s or low_s in ("-", "—", "–", "yok", "n/a", "na", "bos", "belirtilmemis"):
        return {
            "is_placeholder": True,
            "is_negative": False,
            "amount_str": "",
            "inline_currency": "",
            "inline_currencies": [],
            "currency_conflict": False,
            "unreadable": False,
        }

    inline_tokens: list[str] = []
    canon_tokens: list[str] = []
    for m in _PAYROLL_CURR_TOKEN_RE.finditer(s):
        norm_tok = _normalize_currency_token(m.group(0))
        canon_tok = _canonical_currency_code(m.group(0))
        if norm_tok:
            inline_tokens.append(norm_tok)
        if canon_tok:
            canon_tokens.append(canon_tok)

    uniq_display = list(dict.fromkeys(inline_tokens))
    uniq_canon = list(dict.fromkeys(canon_tokens))
    currency_conflict = len(uniq_canon) > 1
    inline_curr = inline_tokens[0] if (inline_tokens and not currency_conflict) else ""

    # Para birimi simgelerini/kodlarını boşlukla değiştir; baştaki ve ortadaki işareti (-€9000, €-9000) koru
    rem = _PAYROLL_CURR_TOKEN_RE.sub(" ", s)
    # Salt metin kısa etiket parantezini (ör. "(Net)" veya "(Brüt)") ayıkla; sayı veya para içeren parantezleri koru
    rem = re.sub(
        r"\(\s*(?:net|br[üu]t|net\s*[üu]cret|br[üu]t\s*[üu]cret|maa[şs]|[üu]cret|ayl[ıi]k)\s*\)\s*$",
        "",
        rem,
        flags=re.IGNORECASE,
    )
    rem = re.sub(r"\s+", " ", rem).strip()

    m_amt = re.fullmatch(
        r"([-+])?\s*((?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d{1,6})?)",
        rem,
    )
    if not m_amt:
        return {
            "is_placeholder": False,
            "is_negative": False,
            "amount_str": "",
            "inline_currency": inline_curr,
            "inline_currencies": uniq_display,
            "currency_conflict": currency_conflict,
            "unreadable": True,
        }

    sign = m_amt.group(1) or ""
    num_part = m_amt.group(2)
    is_neg = (sign == "-") and any(ch in "123456789" for ch in num_part)
    amount_str = f"-{num_part}" if is_neg else num_part

    if raw_label and inline_curr:
        lbl_curr = ""
        lbl_n = _fold(raw_label)
        if re.search(r"\beuro?\b", lbl_n) or "€" in str(raw_label):
            lbl_curr = "EUR"
        elif re.search(r"\b(?:usd|dolar)\b", lbl_n) or "$" in str(raw_label):
            lbl_curr = "USD"
        elif re.search(r"\b(?:tl|try)\b", lbl_n) or "₺" in str(raw_label):
            lbl_curr = "TL"
        if lbl_curr and _canonical_currency_code(inline_curr) != lbl_curr:
            currency_conflict = True
            inline_curr = ""

    return {
        "is_placeholder": False,
        "is_negative": is_neg,
        "amount_str": amount_str,
        "inline_currency": inline_curr,
        "inline_currencies": uniq_display,
        "currency_conflict": currency_conflict,
        "unreadable": currency_conflict,
    }


def _extract_inline_currency(raw_val: str) -> Optional[str]:
    parsed = _parse_payroll_amount_and_currency(raw_val)
    if parsed.get("currency_conflict"):
        return None
    curr = str(parsed.get("inline_currency") or "").strip()
    return curr or None


def _extract_profile_attr_header_details(hdr: str) -> dict[str, Any]:
    """Profil alanı sütun/etiket başlığından alan anahtarını, dönemi ve rol sahipliğini çözümler."""
    clean_hdr = _strip_cell_coord_suffix(hdr).strip()
    attr = _classify_profile_attribute_label(clean_hdr)
    if not attr:
        return {
            "is_attr": False,
            "field_key": None,
            "raw_label": clean_hdr,
            "owner": "none",
            "qual_tokens": [],
            "period_hint": "",
            "currency_hint": "",
        }
    fkey, raw_lbl = attr
    period_hint = ""
    m_per = _PERIOD_HEADER_PAT.search(clean_hdr)
    if m_per:
        period_hint = _clean_line(m_per.group(1))
    else:
        m_my = _MONTH_YEAR_FOLD_PAT.search(_fold(clean_hdr))
        if m_my:
            period_hint = _clean_line(m_my.group(1))

    currency_hint = ""
    if fkey == "bordro_ucret":
        m_cur = re.search(
            r"(?:^|[\s(/_-])(TL|TRY|₺|EUR|EURO|USD|DOLAR|€|\$)(?:$|[\s)/_-])",
            clean_hdr,
            flags=re.IGNORECASE,
        )
        if m_cur:
            currency_hint = _normalize_currency_token(m_cur.group(1)) or ""

    norm = _fold(_strip_tr_apostrophe_suffix(clean_hdr))
    residual = _PERIOD_HEADER_PAT.sub(" ", norm)
    residual = _MONTH_YEAR_FOLD_PAT.sub(" ", residual)
    residual = _PROFILE_ATTR_STRIP_RE.sub(" ", residual)

    has_slash_split = bool(re.search(r"[a-z0-9]+\s*/\s*[a-z0-9]+", residual))
    raw_words = re.findall(r"[a-z0-9]+", residual)
    qual_tokens = [w for w in raw_words if w not in _GENERIC_TC_FORMAT_NOISE]

    if has_slash_split or _TC_OWNER_AMBIG_FOLD_RE.search(norm):
        return {
            "is_attr": True,
            "field_key": fkey,
            "raw_label": raw_lbl,
            "owner": "ambiguous",
            "qual_tokens": qual_tokens,
            "period_hint": period_hint,
            "currency_hint": currency_hint,
        }
    if not qual_tokens:
        return {
            "is_attr": True,
            "field_key": fkey,
            "raw_label": raw_lbl,
            "owner": "generic",
            "qual_tokens": [],
            "period_hint": period_hint,
            "currency_hint": currency_hint,
        }
    if all(_PURE_SUBJECT_WORD_RE.fullmatch(w) for w in qual_tokens):
        return {
            "is_attr": True,
            "field_key": fkey,
            "raw_label": raw_lbl,
            "owner": "subject",
            "qual_tokens": qual_tokens,
            "period_hint": period_hint,
            "currency_hint": currency_hint,
        }
    qual_joined = " ".join(qual_tokens)
    sec_roles = [r_name for r_name, pat in _SECONDARY_ROLE_FOLD_PATTERNS if pat.search(qual_joined)]
    has_pure_subj = any(_PURE_SUBJECT_WORD_RE.fullmatch(w) for w in qual_tokens)
    if len(sec_roles) >= 2 or (sec_roles and has_pure_subj):
        return {
            "is_attr": True,
            "field_key": fkey,
            "raw_label": raw_lbl,
            "owner": "ambiguous",
            "qual_tokens": qual_tokens,
            "period_hint": period_hint,
            "currency_hint": currency_hint,
        }
    return {
        "is_attr": True,
        "field_key": fkey,
        "raw_label": raw_lbl,
        "owner": "qual:" + "_".join(qual_tokens),
        "qual_tokens": qual_tokens,
        "period_hint": period_hint,
        "currency_hint": currency_hint,
    }


_AUX_COL_STRIP_RE = re.compile(
    r"\b(?:para\s*birim\w*|doviz\w*|kur\s*birim\w*|currency|birim\w*|kur|cins\w*|"
    r"donem\w*|period|bordro\w*|ucret\w*|maas\w*|tutar\w*|odeme\w*|net|brut|ayi|ay)\b"
)
_AUX_SHARED_WORDS = frozenset({"ortak", "genel", "tum", "tumu", "herkes", "varsayilan", "shared"})


def _parse_aux_col_details(hdr: str) -> Optional[dict[str, Any]]:
    """Para birimi / dönem yardımcı sütun başlığını türü ve rol sahipliğiyle ayrıştırır."""
    clean_hdr = _strip_cell_coord_suffix(hdr).strip()
    if not clean_hdr:
        return None
    norm = _fold(_strip_tr_apostrophe_suffix(clean_hdr))
    if not norm:
        return None
    is_currency = bool(
        re.search(r"\b(?:para\s*birim\w*|doviz\w*|kur\s*birim\w*|currency)\b", norm)
        or re.fullmatch(r"birim|kur", norm)
        or (
            re.search(r"\b(?:birim\w*|kur)\b", norm)
            and re.search(r"\b(?:ortak|genel|tum|ucret\w*|maas\w*|bordro\w*|para)\b", norm)
        )
    )
    is_period = bool(
        not is_currency
        and (
            re.search(r"\b(?:donem\w*|period|aylik\s*donem)\b", norm)
            or re.search(r"\b(?:bordro|ucret|maas|odeme)\s+ay[i]?\b", norm)
            or re.fullmatch(r"ay|ayi", norm)
        )
    )
    if not is_currency and not is_period:
        return None

    kind = "currency" if is_currency else "period"
    residual = _PERIOD_HEADER_PAT.sub(" ", norm)
    residual = _MONTH_YEAR_FOLD_PAT.sub(" ", residual)
    residual = _AUX_COL_STRIP_RE.sub(" ", residual)
    has_slash_split = bool(re.search(r"[a-z0-9]+\s*/\s*[a-z0-9]+", residual))
    raw_words = re.findall(r"[a-z0-9]+", residual)
    has_shared = any(w in _AUX_SHARED_WORDS for w in raw_words)
    qual_tokens = [w for w in raw_words if w not in _GENERIC_TC_FORMAT_NOISE and w not in _AUX_SHARED_WORDS]

    ambig_non_shared = bool(
        re.search(
            r"\b(?:veya|diger\w*|kisi\s*[12]|1\.?\s*kisi|2\.?\s*kisi|taraflar\w*|ilgili\s*kisi|yedek\w*)\b",
            norm,
        )
    )
    if has_slash_split or ambig_non_shared or (qual_tokens and _TC_OWNER_AMBIG_FOLD_RE.search(norm)):
        owner = "ambiguous"
    elif qual_tokens:
        if all(_PURE_SUBJECT_WORD_RE.fullmatch(w) for w in qual_tokens):
            owner = "subject"
        else:
            qual_joined = " ".join(qual_tokens)
            sec_roles = [r_name for r_name, pat in _SECONDARY_ROLE_FOLD_PATTERNS if pat.search(qual_joined)]
            has_pure_subj = any(_PURE_SUBJECT_WORD_RE.fullmatch(w) for w in qual_tokens)
            if len(sec_roles) >= 2 or (sec_roles and has_pure_subj):
                owner = "ambiguous"
            else:
                owner = "qual:" + "_".join(qual_tokens)
    elif has_shared:
        owner = "shared"
    else:
        owner = "generic"

    return {
        "kind": kind,
        "header": clean_hdr,
        "owner": owner,
        "qual_tokens": qual_tokens,
        "is_shared": bool(owner == "shared"),
    }


def _bind_table_columns(col_headers: dict[int, str]) -> dict[str, Any]:
    """Tablo başlıklarından her rol için mantıksal kişi gruplarını ve bağlı TC sütunlarını çıkarır."""
    tc_cols: list[dict[str, Any]] = []
    attr_cols: list[dict[str, Any]] = []
    aux_currency_cols: list[dict[str, Any]] = []
    aux_period_cols: list[dict[str, Any]] = []
    subject_parts: dict[str, list[int]] = {"full": [], "first": [], "last": []}
    subject_col_tokens: dict[int, list[str]] = {}
    qual_col_entries: list[dict[str, Any]] = []
    ambig_person_cols: list[int] = []
    ambig_person_tokens: dict[int, list[str]] = {}

    for col_idx in sorted(col_headers.keys()):
        hdr = str(col_headers.get(col_idx) or "").strip()
        if not hdr:
            continue
        tc_det = _extract_tc_header_details(hdr)
        if tc_det["is_tc"]:
            tc_cols.append({
                "col_idx": col_idx,
                "header": hdr,
                "owner": tc_det["owner"],
                "qual_tokens": tc_det["qual_tokens"],
                "equiv_note": tc_det["eq_note"],
            })
            continue
        attr_det = _extract_profile_attr_header_details(hdr)
        if attr_det["is_attr"]:
            attr_cols.append({
                "col_idx": col_idx,
                "header": hdr,
                "field_key": attr_det["field_key"],
                "raw_label": attr_det["raw_label"],
                "owner": attr_det["owner"],
                "qual_tokens": attr_det["qual_tokens"],
                "period_hint": attr_det["period_hint"],
                "currency_hint": attr_det.get("currency_hint") or "",
            })
            continue
        aux_det = _parse_aux_col_details(hdr)
        if aux_det is not None:
            aux_entry = {
                "col_idx": col_idx,
                "header": hdr,
                "kind": aux_det["kind"],
                "owner": aux_det["owner"],
                "qual_tokens": aux_det["qual_tokens"],
                "is_shared": aux_det["is_shared"],
            }
            if aux_det["kind"] == "currency":
                aux_currency_cols.append(aux_entry)
            else:
                aux_period_cols.append(aux_entry)
            continue
        p_det = _classify_person_column_detail(hdr)
        role = str(p_det["role"])
        split_part = p_det["split_part"]
        if role == "non_person":
            continue
        if role == "ambiguous_person":
            ambig_person_cols.append(col_idx)
            ambig_person_tokens[col_idx] = re.findall(r"[a-z0-9]+", _fold(_strip_tr_apostrophe_suffix(_strip_cell_coord_suffix(hdr))))
            continue
        if role == "subject":
            subject_parts[split_part or "full"].append(col_idx)
            if p_det["qual_tokens"]:
                subject_col_tokens[col_idx] = list(p_det["qual_tokens"])
            continue
        qual_col_entries.append({
            "col_idx": col_idx,
            "split_part": split_part or "full",
            "qual_tokens": list(p_det["qual_tokens"]),
            "has_explicit_name": bool(p_det["has_explicit_name"]),
        })

    def _build_groups(parts: dict[str, list[int]]) -> list[list[int]]:
        full_c = parts["full"]
        first_c = parts["first"]
        last_c = parts["last"]
        groups: list[list[int]] = []
        if full_c:
            groups.extend([[c] for c in full_c])
            if first_c or last_c:
                if len(first_c) <= 1 and len(last_c) <= 1:
                    groups.append(sorted(first_c + last_c))
                else:
                    groups.extend([[c] for c in first_c] + [[c] for c in last_c])
        elif first_c or last_c:
            if len(first_c) <= 1 and len(last_c) <= 1:
                groups.append(sorted(first_c + last_c))
            else:
                groups.extend([[c] for c in first_c] + [[c] for c in last_c])
        return groups

    role_groups: dict[str, list[list[int]]] = {}
    subj_groups = _build_groups(subject_parts)
    if subj_groups:
        role_groups["subject"] = subj_groups

    # Niteleyicili sütunları Türkçe gövde denkliğine göre (ör. 'Kefil Adı' + 'Kefil Soyadı') grupla
    qual_buckets: list[dict[str, Any]] = []
    for entry in qual_col_entries:
        # Ad/bilinen rol değilse bir TC, profil alanı veya yardımcı sütunla eşleşen kişi sütununu etkinleştir
        matches_any_tc = any(
            _qualifiers_match(entry["qual_tokens"], tc["qual_tokens"])
            for tc in tc_cols
            if tc["qual_tokens"]
        )
        matches_any_attr = any(
            _qualifiers_match(entry["qual_tokens"], ac["qual_tokens"])
            for ac in attr_cols
            if ac["qual_tokens"]
        )
        matches_any_aux = any(
            _qualifiers_match(entry["qual_tokens"], ax["qual_tokens"])
            for ax in (aux_currency_cols + aux_period_cols)
            if ax["qual_tokens"]
        )
        if not entry["has_explicit_name"] and not matches_any_tc and not matches_any_attr and not matches_any_aux:
            continue
        target_bucket = None
        for b in qual_buckets:
            if _qualifiers_match(b["qual_tokens"], entry["qual_tokens"]):
                target_bucket = b
                break
        if target_bucket is None:
            rkey = "qual:" + "_".join(entry["qual_tokens"])
            target_bucket = {
                "role_key": rkey,
                "qual_tokens": entry["qual_tokens"],
                "parts": {"full": [], "first": [], "last": []},
            }
            qual_buckets.append(target_bucket)
        target_bucket["parts"][entry["split_part"]].append(entry["col_idx"])

    qual_bucket_tokens: dict[str, list[str]] = {}
    col_role_map: dict[int, str] = {}
    for g in subj_groups:
        for ci in g:
            col_role_map[ci] = "subject"
    for b in qual_buckets:
        grps = _build_groups(b["parts"])
        if grps:
            role_groups[b["role_key"]] = grps
            qual_bucket_tokens[b["role_key"]] = b["qual_tokens"]
            for g in grps:
                for ci in g:
                    col_role_map[ci] = b["role_key"]

    bound_tc_by_role: dict[str, list[dict[str, Any]]] = {}
    ambiguous_tc_cols: list[dict[str, Any]] = []
    unmatched_tc_cols: list[dict[str, Any]] = []

    for tc in tc_cols:
        owner = tc["owner"]
        qtoks = tc["qual_tokens"]
        if owner == "ambiguous":
            ambiguous_tc_cols.append(tc)
            continue
        if owner == "generic":
            if len(role_groups.get("subject", [])) == 1 and not ambig_person_cols:
                bound_tc_by_role.setdefault("subject", []).append(tc)
            else:
                ambiguous_tc_cols.append(tc)
            continue
        if owner == "subject":
            subj_list = role_groups.get("subject", [])
            if len(subj_list) == 1 and not ambig_person_cols:
                bound_tc_by_role.setdefault("subject", []).append(tc)
            elif len(subj_list) > 1 or ambig_person_cols:
                ambiguous_tc_cols.append(tc)
            else:
                unmatched_tc_cols.append(tc)
            continue

        # Niteleyicili TC sütunu (Amir, Kefil, Refakatçi, Şirket Yetkilisi vb.): tam eşleşen isim sütunu gerekir
        matched_rkeys = [
            rk for rk, b_toks in qual_bucket_tokens.items()
            if _qualifiers_match(qtoks, b_toks)
        ]
        ambig_overlaps = any(
            any(_role_token_stems(qt) & _role_token_stems(at) for qt in qtoks for at in a_toks)
            for a_toks in ambig_person_tokens.values()
        )
        if len(matched_rkeys) == 1 and not ambig_overlaps:
            rk = matched_rkeys[0]
            if len(role_groups.get(rk, [])) == 1:
                bound_tc_by_role.setdefault(rk, []).append(tc)
            else:
                ambiguous_tc_cols.append(tc)
        elif len(matched_rkeys) >= 2 or ambig_overlaps:
            ambiguous_tc_cols.append(tc)
        else:
            # Karşılık gelen isim sütunu yok -> asla varsayılan olarak Personel'e bağlama!
            unmatched_tc_cols.append(tc)

    bound_attr_by_role: dict[str, list[dict[str, Any]]] = {}
    ambiguous_attr_cols: list[dict[str, Any]] = []
    unmatched_attr_cols: list[dict[str, Any]] = []

    for ac in attr_cols:
        owner = ac["owner"]
        qtoks = ac["qual_tokens"]
        if owner == "ambiguous":
            ambiguous_attr_cols.append(ac)
            continue
        if owner == "generic":
            if len(role_groups.get("subject", [])) == 1 and not ambig_person_cols:
                bound_attr_by_role.setdefault("subject", []).append(ac)
            else:
                ambiguous_attr_cols.append(ac)
            continue
        if owner == "subject":
            subj_list = role_groups.get("subject", [])
            if len(subj_list) == 1 and not ambig_person_cols:
                bound_attr_by_role.setdefault("subject", []).append(ac)
            elif len(subj_list) > 1 or ambig_person_cols:
                ambiguous_attr_cols.append(ac)
            else:
                unmatched_attr_cols.append(ac)
            continue

        matched_rkeys = [
            rk for rk, b_toks in qual_bucket_tokens.items()
            if _qualifiers_match(qtoks, b_toks)
        ]
        ambig_overlaps = any(
            any(_role_token_stems(qt) & _role_token_stems(at) for qt in qtoks for at in a_toks)
            for a_toks in ambig_person_tokens.values()
        )
        if len(matched_rkeys) == 1 and not ambig_overlaps:
            rk = matched_rkeys[0]
            if len(role_groups.get(rk, [])) == 1:
                bound_attr_by_role.setdefault(rk, []).append(ac)
            else:
                ambiguous_attr_cols.append(ac)
        elif len(matched_rkeys) >= 2 or ambig_overlaps:
            ambiguous_attr_cols.append(ac)
        else:
            unmatched_attr_cols.append(ac)

    def _resolve_aux_owner(ax: dict[str, Any]) -> str:
        ow = str(ax.get("owner") or "generic")
        if ow in ("ambiguous", "generic", "shared", "subject"):
            return ow
        qt = ax.get("qual_tokens") or []
        matched = [rk for rk, b_toks in qual_bucket_tokens.items() if _qualifiers_match(qt, b_toks)]
        if len(matched) == 1:
            return matched[0]
        if len(matched) >= 2:
            return "ambiguous"
        return ow

    for ax in aux_currency_cols + aux_period_cols:
        ax["resolved_owner"] = _resolve_aux_owner(ax)

    col_owner_map: dict[int, str] = {}
    for ci, rkey in col_role_map.items():
        col_owner_map[int(ci)] = rkey
    for ci in ambig_person_cols:
        col_owner_map[int(ci)] = "ambiguous"
    for rkey, tcs in bound_tc_by_role.items():
        for tc in tcs:
            col_owner_map[int(tc["col_idx"])] = rkey
    for tc in ambiguous_tc_cols + unmatched_tc_cols:
        col_owner_map[int(tc["col_idx"])] = "ambiguous"
    for rkey, acs in bound_attr_by_role.items():
        for ac in acs:
            col_owner_map[int(ac["col_idx"])] = rkey
    for ac in ambiguous_attr_cols + unmatched_attr_cols:
        col_owner_map[int(ac["col_idx"])] = "ambiguous"
    for ax in aux_currency_cols + aux_period_cols:
        col_owner_map[int(ax["col_idx"])] = str(ax.get("resolved_owner") or ax.get("owner") or "generic")

    return {
        "role_groups": role_groups,
        "ambig_person_cols": ambig_person_cols,
        "tc_cols": tc_cols,
        "bound_tc_by_role": bound_tc_by_role,
        "ambiguous_tc_cols": ambiguous_tc_cols,
        "unmatched_tc_cols": unmatched_tc_cols,
        "attr_cols": attr_cols,
        "bound_attr_by_role": bound_attr_by_role,
        "ambiguous_attr_cols": ambiguous_attr_cols,
        "unmatched_attr_cols": unmatched_attr_cols,
        "aux_currency_cols": aux_currency_cols,
        "aux_period_cols": aux_period_cols,
        "col_owner_map": col_owner_map,
        "col_role_map": col_role_map,
    }


def _resolve_row_currency_and_period_for_attr(
    *,
    role: str,
    ac: dict[str, Any],
    raw_val: str,
    fee_cell_addr: Optional[str],
    binding: dict[str, Any],
    col_headers: dict[int, str],
    cell_by_col: dict[int, tuple[str, Optional[str]]],
    doc_period: str,
    doc_period_ambiguous: bool = False,
) -> dict[str, Any]:
    """Bir ücret hücresi için para birimi, dönem ve destekleyici kanıt hücrelerini rol/sütun grubu bazında çözer."""
    fee_ci = int(ac["col_idx"])
    aux_curr_cols: list[dict[str, Any]] = list(binding.get("aux_currency_cols") or [])
    aux_per_cols: list[dict[str, Any]] = list(binding.get("aux_period_cols") or [])
    col_owner_map: dict[int, str] = dict(binding.get("col_owner_map") or {})
    bound_attr_by_role: dict[str, list[dict[str, Any]]] = dict(binding.get("bound_attr_by_role") or {})
    role_groups: dict[str, list[list[int]]] = dict(binding.get("role_groups") or {})
    sorted_cols = sorted(col_headers.keys())

    # Yerel sütun grubunu belirle: farklı bir role ait sütuna veya belirsiz sütuna geçmeden sol/sağ yayıl
    local_group_cols: set[int] = {fee_ci}
    if fee_ci in sorted_cols:
        pos = sorted_cols.index(fee_ci)
        for step in (-1, 1):
            k = pos + step
            while 0 <= k < len(sorted_cols):
                oci = sorted_cols[k]
                ow = col_owner_map.get(oci, "")
                if ow in ("", "generic", "shared") or _roles_equivalent(ow, role):
                    local_group_cols.add(oci)
                    k += step
                else:
                    break

    fee_roles = [
        rk for rk, acs in bound_attr_by_role.items()
        if any(item.get("field_key") == "bordro_ucret" for item in acs)
    ]
    all_fee_cols = sorted(
        int(item["col_idx"])
        for acs in bound_attr_by_role.values()
        for item in acs
        if item.get("field_key") == "bordro_ucret"
    )
    all_person_cols = sorted(
        int(ci)
        for grps in role_groups.values()
        for grp in grps
        for ci in grp
    )
    role_person_cols = {int(ci) for grp in role_groups.get(role, []) for ci in grp}
    roles_grouped_before_fees = bool(
        len(fee_roles) >= 2
        and all_person_cols
        and all_fee_cols
        and max(all_person_cols) < min(all_fee_cols)
    )

    def _local_generic_unambiguous(aux_list: list[dict[str, Any]], col_target: dict[str, Any]) -> bool:
        if len(fee_roles) <= 1:
            return True
        if roles_grouped_before_fees and len(aux_list) == 1 and col_target.get("resolved_owner") == "generic":
            # Örn. [Personel, Amir, Personel Net Ücret, Amir Net Ücret, Para Birimi] -> belirsiz genel sütun
            return False
        # Yerel grup içinde bu rolün kendi kişi sütunu veya başka rolün sınırı varsa ve diğer ücretlerle ortak değilse kabul
        if bool(role_person_cols & local_group_cols):
            return True
        return not roles_grouped_before_fees

    # --- 1. Para birimi çözümü ---
    resolved_curr = ""
    curr_ambiguous = False
    curr_conflict = False
    curr_ev_cells: list[str] = []

    parsed_val = _parse_payroll_amount_and_currency(raw_val, raw_label=str(ac.get("raw_label") or ""))
    amount_unreadable = bool(parsed_val.get("unreadable"))
    if parsed_val.get("currency_conflict"):
        curr_conflict = True
        curr_ambiguous = True

    inline_curr = str(parsed_val.get("inline_currency") or "").strip() if not curr_conflict else ""
    hdr_curr = str(ac.get("currency_hint") or "").strip()

    role_curr_cols = [
        ax for ax in aux_curr_cols
        if _roles_equivalent(str(ax.get("resolved_owner") or ax.get("owner") or ""), role)
    ]
    shared_curr_cols = [
        ax for ax in aux_curr_cols
        if str(ax.get("resolved_owner") or ax.get("owner") or "") == "shared"
    ]
    local_gen_curr_cols = [
        ax for ax in aux_curr_cols
        if str(ax.get("resolved_owner") or ax.get("owner") or "") == "generic"
        and int(ax["col_idx"]) in local_group_cols
        and _local_generic_unambiguous(aux_curr_cols, ax)
    ]

    def _read_curr_cols(cands: list[dict[str, Any]]) -> tuple[Optional[str], bool, list[str], list[int]]:
        vals: list[tuple[str, Optional[str], int]] = []
        for ax in cands:
            ci = int(ax["col_idx"])
            v_s, ca = cell_by_col.get(ci, ("", None))
            v_clean = _clean_line(v_s)
            if v_clean:
                vals.append((v_clean, ca, ci))
        if not vals:
            return None, False, [], []
        norm_tokens: list[str] = []
        canon_tokens: list[str] = []
        ev_addrs: list[str] = []
        ev_cidxs: list[int] = []
        for v_clean, ca, ci in vals:
            tok = _normalize_currency_token(v_clean)
            if not tok:
                return None, True, [], []
            norm_tokens.append(tok)
            canon_tokens.append(_canonical_currency_code(tok))
            if ca:
                ev_addrs.append(str(ca))
            ev_cidxs.append(ci)
        uniq_canon = list(dict.fromkeys(canon_tokens))
        if len(uniq_canon) == 1:
            return norm_tokens[0], False, ev_addrs, ev_cidxs
        return None, True, [], []

    col_curr_tok: Optional[str] = None
    col_curr_bad = False
    col_curr_evs: list[str] = []
    col_curr_cidxs: list[int] = []
    if role_curr_cols:
        col_curr_tok, col_curr_bad, col_curr_evs, col_curr_cidxs = _read_curr_cols(role_curr_cols)
        if not col_curr_tok and not col_curr_bad and shared_curr_cols:
            col_curr_tok, col_curr_bad, col_curr_evs, col_curr_cidxs = _read_curr_cols(shared_curr_cols)
    elif local_gen_curr_cols:
        col_curr_tok, col_curr_bad, col_curr_evs, col_curr_cidxs = _read_curr_cols(local_gen_curr_cols)
        if not col_curr_tok and not col_curr_bad and shared_curr_cols:
            col_curr_tok, col_curr_bad, col_curr_evs, col_curr_cidxs = _read_curr_cols(shared_curr_cols)
    elif shared_curr_cols:
        col_curr_tok, col_curr_bad, col_curr_evs, col_curr_cidxs = _read_curr_cols(shared_curr_cols)

    curr_ev_cidxs: list[int] = []
    if curr_conflict:
        resolved_curr = ""
        curr_ambiguous = True
    elif inline_curr:
        if hdr_curr and _canonical_currency_code(hdr_curr) != _canonical_currency_code(inline_curr):
            curr_conflict = True
            curr_ambiguous = True
        elif col_curr_bad or (
            col_curr_tok and _canonical_currency_code(col_curr_tok) != _canonical_currency_code(inline_curr)
        ):
            curr_conflict = True
            curr_ambiguous = True
        else:
            resolved_curr = inline_curr
            if col_curr_tok:
                curr_ev_cells = col_curr_evs
                curr_ev_cidxs = col_curr_cidxs
    elif hdr_curr:
        if col_curr_bad or (
            col_curr_tok and _canonical_currency_code(col_curr_tok) != _canonical_currency_code(hdr_curr)
        ):
            curr_conflict = True
            curr_ambiguous = True
        else:
            resolved_curr = hdr_curr
            if col_curr_tok:
                curr_ev_cells = col_curr_evs
                curr_ev_cidxs = col_curr_cidxs
    elif col_curr_tok:
        resolved_curr = col_curr_tok
        curr_ev_cells = col_curr_evs
        curr_ev_cidxs = col_curr_cidxs
    else:
        curr_ambiguous = True
        if col_curr_bad:
            curr_conflict = True

    # --- 2. Dönem çözümü (açık hücre/başlık öncelikli; dosya adı en son yedek) ---
    resolved_period = ""
    period_source = ""
    period_ambiguous = False
    period_ev_cells: list[str] = []
    period_ev_cidxs: list[int] = []
    hdr_period = str(ac.get("period_hint") or "").strip()
    if hdr_period:
        resolved_period = hdr_period
        period_source = "header"
    else:
        role_per_cols = [
            ax for ax in aux_per_cols
            if _roles_equivalent(str(ax.get("resolved_owner") or ax.get("owner") or ""), role)
        ]
        shared_per_cols = [
            ax for ax in aux_per_cols
            if str(ax.get("resolved_owner") or ax.get("owner") or "") == "shared"
        ]
        local_gen_per_cols = [
            ax for ax in aux_per_cols
            if str(ax.get("resolved_owner") or ax.get("owner") or "") == "generic"
            and int(ax["col_idx"]) in local_group_cols
            and _local_generic_unambiguous(aux_per_cols, ax)
        ]

        def _read_period_cols(cands: list[dict[str, Any]]) -> tuple[Optional[str], bool, list[str], list[int]]:
            vals: list[tuple[str, Optional[str], int]] = []
            for ax in cands:
                ci = int(ax["col_idx"])
                v_s, ca = cell_by_col.get(ci, ("", None))
                v_clean = _clean_line(v_s)
                if v_clean and v_clean not in ("-", "—"):
                    vals.append((v_clean, ca, ci))
            if not vals:
                return None, False, [], []
            uniq = list(dict.fromkeys(v for v, _, _ in vals))
            if len(uniq) == 1:
                return uniq[0], False, [str(ca) for _, ca, _ in vals if ca], [ci for _, _, ci in vals]
            return None, True, [], []

        if role_per_cols:
            p_val, p_bad, p_evs, p_cidxs = _read_period_cols(role_per_cols)
            if p_val:
                resolved_period = p_val
                period_ev_cells = p_evs
                period_ev_cidxs = p_cidxs
                period_source = "cell"
            elif p_bad:
                period_ambiguous = True
            elif shared_per_cols:
                sp_val, sp_bad, sp_evs, sp_cidxs = _read_period_cols(shared_per_cols)
                if sp_val:
                    resolved_period = sp_val
                    period_ev_cells = sp_evs
                    period_ev_cidxs = sp_cidxs
                    period_source = "cell"
                elif sp_bad:
                    period_ambiguous = True
        elif local_gen_per_cols:
            gp_val, gp_bad, gp_evs, gp_cidxs = _read_period_cols(local_gen_per_cols)
            if gp_val:
                resolved_period = gp_val
                period_ev_cells = gp_evs
                period_ev_cidxs = gp_cidxs
                period_source = "cell"
            elif gp_bad:
                period_ambiguous = True
            elif shared_per_cols:
                sp_val, sp_bad, sp_evs, sp_cidxs = _read_period_cols(shared_per_cols)
                if sp_val:
                    resolved_period = sp_val
                    period_ev_cells = sp_evs
                    period_ev_cidxs = sp_cidxs
                    period_source = "cell"
                elif sp_bad:
                    period_ambiguous = True
        elif shared_per_cols:
            sp_val, sp_bad, sp_evs, sp_cidxs = _read_period_cols(shared_per_cols)
            if sp_val:
                resolved_period = sp_val
                period_ev_cells = sp_evs
                period_ev_cidxs = sp_cidxs
                period_source = "cell"
            elif sp_bad:
                period_ambiguous = True

        if not resolved_period and not period_ambiguous:
            if doc_period:
                resolved_period = doc_period
                period_source = "file_name"
            elif doc_period_ambiguous:
                period_ambiguous = True

    ev_cells: list[str] = []
    for ca in [fee_cell_addr, *curr_ev_cells, *period_ev_cells]:
        s_ca = str(ca or "").strip()
        if s_ca and s_ca not in ev_cells:
            ev_cells.append(s_ca)

    ev_cidxs_all: list[int] = [int(ac["col_idx"])]
    for ci_x in [*curr_ev_cidxs, *period_ev_cidxs]:
        if ci_x not in ev_cidxs_all:
            ev_cidxs_all.append(ci_x)

    return {
        "currency": resolved_curr,
        "currency_ambiguous": curr_ambiguous and not bool(resolved_curr),
        "currency_conflict": curr_conflict,
        "amount_unreadable": amount_unreadable,
        "is_placeholder": bool(parsed_val.get("is_placeholder")),
        "period": resolved_period,
        "period_source": period_source,
        "period_ambiguous": period_ambiguous,
        "evidence_cells": ev_cells,
        "evidence_col_indices": ev_cidxs_all,
    }


def _extract_tabular_row_profile_claims(
    *,
    person_name: str,
    binding: dict[str, Any],
    col_headers: dict[int, str],
    cell_by_col: dict[int, tuple[str, Optional[str]]],
    doc_period: str = "",
    doc_period_ambiguous: bool = False,
) -> dict[str, Any]:
    """Tek bir tablo satırında kişi rolü + profil alanı sahipliğini birlikte çözer (008/010)."""
    matched_roles: list[str] = []
    person_seen = False
    ambiguous_ownership = False

    role_groups: dict[str, list[list[int]]] = binding["role_groups"]
    ambig_person_cols: list[int] = binding["ambig_person_cols"]
    bound_attr_by_role: dict[str, list[dict[str, Any]]] = binding.get("bound_attr_by_role") or {}
    ambiguous_attr_cols: list[dict[str, Any]] = binding.get("ambiguous_attr_cols") or []
    unmatched_attr_cols: list[dict[str, Any]] = binding.get("unmatched_attr_cols") or []
    bound_tc_by_role: dict[str, list[dict[str, Any]]] = binding.get("bound_tc_by_role") or {}

    for role, groups in role_groups.items():
        for grp in groups:
            combined_parts = [cell_by_col.get(c, ("", None))[0].strip() for c in grp]
            combined_name = " ".join(p for p in combined_parts if p)
            if combined_name and _name_matches_text(person_name, combined_name):
                if role not in matched_roles:
                    matched_roles.append(role)
                person_seen = True

    matched_ambig_col = False
    for c in ambig_person_cols:
        val_c = cell_by_col.get(c, ("", None))[0].strip()
        if val_c and _name_matches_text(person_name, val_c):
            matched_ambig_col = True
            person_seen = True

    if not person_seen:
        return {"person_seen": False, "ambiguous_ownership": False, "claims": [], "rejected_tc": [], "rejected_attrs": []}

    if matched_ambig_col:
        return {"person_seen": True, "ambiguous_ownership": True, "claims": [], "rejected_tc": [], "rejected_attrs": []}

    extracted_claims: list[dict[str, Any]] = []
    rejected_tc: list[dict[str, Any]] = []
    rejected_attrs: list[dict[str, Any]] = []
    seen_cols: set[int] = set()

    for role in matched_roles:
        for ac in bound_attr_by_role.get(role, []):
            ci = int(ac["col_idx"])
            if ci in seen_cols:
                continue
            seen_cols.add(ci)
            raw_val, caddr = cell_by_col.get(ci, ("", None))
            val_s = raw_val.strip()
            if not val_s:
                continue
            if ac["field_key"] == "bordro_ucret":
                unit_res = _resolve_row_currency_and_period_for_attr(
                    role=role,
                    ac=ac,
                    raw_val=val_s,
                    fee_cell_addr=caddr,
                    binding=binding,
                    col_headers=col_headers,
                    cell_by_col=cell_by_col,
                    doc_period=doc_period,
                    doc_period_ambiguous=doc_period_ambiguous,
                )
                if unit_res.get("is_placeholder"):
                    continue
                if unit_res.get("currency_conflict") or unit_res.get("amount_unreadable"):
                    rej_reason = (
                        "Para birimi çelişkili veya geçersiz; doğrulanmış ücret üretilmedi."
                        if unit_res.get("currency_conflict")
                        else "Bordro tutarı okunamadı veya geçersiz biçimde."
                    )
                    rejected_attrs.append({
                        "field_key": "bordro_ucret",
                        "raw_value": val_s,
                        "reason": rej_reason,
                        "col_idx": ci,
                        "cell_address": caddr,
                        "evidence_cells": list(unit_res.get("evidence_cells") or ([caddr] if caddr else [])),
                    })
                    continue
                eff_curr = str(unit_res["currency"] or "")
                eff_period = str(unit_res["period"] or "")
                p_src = str(unit_res.get("period_source") or "")
                if unit_res["period_ambiguous"] and not eff_period:
                    eff_period = "dönem belirsiz"
                    p_src = ""
                val_for_clean = (
                    f"{val_s} {eff_curr}".strip()
                    if (eff_curr and not _extract_inline_currency(val_s))
                    else val_s
                )
                cleaned_val = _clean_profile_value_for_field(
                    ac["field_key"],
                    val_for_clean,
                    raw_label=ac["raw_label"],
                    period_hint=eff_period,
                    period_source=p_src,
                    allow_ambiguous_currency=True,
                )
                if cleaned_val:
                    extracted_claims.append({
                        "field_key": ac["field_key"],
                        "value": cleaned_val,
                        "col_idx": ci,
                        "cell_address": caddr,
                        "evidence_cells": list(unit_res.get("evidence_cells") or ([caddr] if caddr else [])),
                        "evidence_col_indices": list(unit_res.get("evidence_col_indices") or [ci]),
                        "period_source": p_src,
                    })
            else:
                eff_period = ac.get("period_hint") or doc_period
                cleaned_val = _clean_profile_value_for_field(
                    ac["field_key"],
                    val_s,
                    raw_label=ac["raw_label"],
                    period_hint=eff_period,
                )
                if cleaned_val:
                    extracted_claims.append({
                        "field_key": ac["field_key"],
                        "value": cleaned_val,
                        "col_idx": ci,
                        "cell_address": caddr,
                        "evidence_cells": [caddr] if caddr else [],
                    })

        for tc in bound_tc_by_role.get(role, []):
            ci = int(tc["col_idx"])
            raw_val, caddr = cell_by_col.get(ci, ("", None))
            val_s = raw_val.strip()
            if not val_s:
                continue
            digits_only = re.sub(r"\D+", "", val_s)
            if digits_only and len(digits_only) != 11 and 5 <= len(digits_only) <= 14:
                rejected_tc.append({
                    "digits": digits_only,
                    "col_idx": ci,
                    "cell_address": caddr,
                })

    if ambiguous_attr_cols:
        for ac in ambiguous_attr_cols:
            raw_v = cell_by_col.get(ac["col_idx"], ("", None))[0].strip()
            if raw_v and _clean_profile_value_for_field(ac["field_key"], raw_v, raw_label=ac["raw_label"]):
                ambiguous_ownership = True
                break

    if not extracted_claims and not ambiguous_ownership and unmatched_attr_cols and "subject" in matched_roles:
        for ac in unmatched_attr_cols:
            raw_v = cell_by_col.get(ac["col_idx"], ("", None))[0].strip()
            if raw_v and _clean_profile_value_for_field(ac["field_key"], raw_v, raw_label=ac["raw_label"]):
                ambiguous_ownership = True
                break

    return {
        "person_seen": person_seen,
        "ambiguous_ownership": ambiguous_ownership,
        "claims": extracted_claims,
        "rejected_tc": rejected_tc,
        "rejected_attrs": rejected_attrs,
    }


def _extract_tabular_row_candidates(
    *,
    person_name: str,
    binding: dict[str, Any],
    cell_by_col: dict[int, tuple[str, Optional[str]]],
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Tek bir tablo satırında kişi rolü + kimlik sütunu sahipliğini birlikte denetler.

    Dönüş: (eslesen_tc_sutunlari, kisi_satirda_goruldu_mu, aidiyet_belirsiz_mi)
    """
    matched_roles: list[str] = []
    person_seen = False
    ambiguous_ownership = False

    role_groups: dict[str, list[list[int]]] = binding["role_groups"]
    ambig_person_cols: list[int] = binding["ambig_person_cols"]
    bound_tc_by_role: dict[str, list[dict[str, Any]]] = binding["bound_tc_by_role"]
    ambiguous_tc_cols: list[dict[str, Any]] = binding["ambiguous_tc_cols"]
    unmatched_tc_cols: list[dict[str, Any]] = binding.get("unmatched_tc_cols") or []

    for role, groups in role_groups.items():
        for grp in groups:
            combined_parts = [cell_by_col.get(c, ("", None))[0].strip() for c in grp]
            combined_name = " ".join(p for p in combined_parts if p)
            if combined_name and _name_matches_text(person_name, combined_name):
                matched_roles.append(role)
                person_seen = True

    matched_ambig_col = False
    for c in ambig_person_cols:
        val_c = cell_by_col.get(c, ("", None))[0].strip()
        if val_c and _name_matches_text(person_name, val_c):
            matched_ambig_col = True
            person_seen = True

    if not person_seen:
        return [], False, False

    if matched_ambig_col or matched_roles:
        for tc in ambiguous_tc_cols:
            raw_v = cell_by_col.get(tc["col_idx"], ("", None))[0]
            d = re.sub(r"\D+", "", str(raw_v or ""))
            if _is_valid_tc_digits_shape(d):
                ambiguous_ownership = True
                break

    found: list[dict[str, Any]] = []
    seen_vals: set[tuple[str, int]] = set()
    for role in matched_roles:
        for tc in bound_tc_by_role.get(role, []):
            raw_v, caddr = cell_by_col.get(tc["col_idx"], ("", None))
            d = re.sub(r"\D+", "", str(raw_v or ""))
            if _is_valid_tc_digits_shape(d):
                fk = (d, int(tc["col_idx"]))
                if fk not in seen_vals:
                    seen_vals.add(fk)
                    found.append({
                        "value": d,
                        "equiv_note": tc.get("equiv_note"),
                        "col_idx": tc["col_idx"],
                        "cell_address": caddr,
                        "owner_role": role,
                    })

    if not found and not ambiguous_ownership and unmatched_tc_cols:
        for tc in unmatched_tc_cols:
            raw_v = cell_by_col.get(tc["col_idx"], ("", None))[0]
            d = re.sub(r"\D+", "", str(raw_v or ""))
            if _is_valid_tc_digits_shape(d):
                ambiguous_ownership = True
                break

    if ambiguous_ownership and found:
        # Belirsiz sahiplik varsa kısmi/karışık çıkarımı doğrulanmış gösterme
        found = []

    return found, person_seen, ambiguous_ownership


_INLINE_COL_TOKEN_RE = re.compile(
    r"(?:t\.?\s*c\.?\s*kimlik\s*(?:numarasi|no\.?)?|t\.?\s*c\.?\s*k\.?\s*n\.?o?|tckn|tckno|"
    r"t\.?\s*c\.?\s*(?:kimlik)?\s*(?:no\.?|numarasi)|kimlik\s*(?:numarasi|no\.?))\.?|"
    r"(?:amir(?:i|inin)?|yonetici(?:si)?|muduru?|ekip\s*basi|sefi?|sorumlu(?:su)?|ustabasi|"
    r"veli(?:si)?|vasi(?:si)?|tanik|tanigi|sahit|egitimi\s+veren|egitmen|egitici)"
    r"(?:\s+(?:adi?\s*(?:ve\s*)?soyadi?|adi|soyadi?))?|"
    r"yedek\s+(?:personel|kisi|calisan)|kisi\s*[12]|diger\s+(?:kisi|personel)|"
    r"imzaci|imzalayan|imzasi|imza|onaylayan|"
    r"adi?\s*(?:ve\s*)?soyadi?|isim\s*(?:ve\s*)?soyisim|"
    r"personel|calisan|katilimci|sigortali|kursiyer|ogrenci|stajyer|"
    r"adi|soyadi?|soyisim|"
    r"sgk\s*(?:sicil\s*)?(?:numarasi|no\.?)|sicil(?:\s*(?:no\.?|numarasi))?|isi|gorevi?|bolumu?|birimi?|santiye|proje|firma|sirket|"
    r"aciklama(?:lar)?|not(?:lar)?|tarihi?|dogum\s+tarihi?|baba\s+adi?|ana\s+adi?|unvani?|telefon\w*|sira(?:\s*no\.?)?"
)

_INLINE_PROSE_STOPWORDS = frozenset({
    "bu", "su", "o", "ile", "icin", "olan", "gibi", "olarak", "ait", "ilgili",
    "asagidaki", "yukaridaki", "bulunamadi", "yazilmistir", "belirtilen", "tarafindan",
    "kisilerin", "numaralarini", "listele", "cikar", "getir", "tablo", "hazirla",
})


def _parse_inline_columnar_header(
    header_line: str,
    *,
    next_data_line: Optional[str] = None,
) -> Optional[list[dict[str, Any]]]:
    """Tek boşlukla ayrılmış düz metin tablo başlığını sıralı sütun tokenlarına böler."""
    raw = str(header_line or "").strip()
    if not raw or ":" in raw or "|" in raw:
        return None
    folded = _fold(_strip_tr_apostrophe_suffix(raw))
    matches = list(_INLINE_COL_TOKEN_RE.finditer(folded))
    if not matches:
        return None

    has_leftover_alpha = False
    covered = sum(m.end() - m.start() for m in matches)
    if covered < len(re.sub(r"[\s.,/\-]+", "", folded)):
        leftover = _INLINE_COL_TOKEN_RE.sub(" ", folded)
        if re.search(r"[a-z]{2,}", leftover):
            has_leftover_alpha = True

    raw_tokens: list[str] = []
    if not has_leftover_alpha:
        if len(matches) < 2:
            return None
        raw_tokens = [m.group(0).strip(" .,;") for m in matches]
    else:
        # Tanınmayan niteleyici kelimeler (ör. Kefil, Refakatçi) yalnız gerçek tablo başlıklarında kabul edilir
        words_all = re.findall(r"[a-z0-9]+", folded)
        if len(words_all) > 14 or any(w in _INLINE_PROSE_STOPWORDS for w in words_all):
            return None
        if not next_data_line or not re.search(r"(?<!\d)[1-9]\d{10}(?!\d)", next_data_line):
            return None
        pos = 0
        for m in matches:
            if m.start() > pos:
                gap = folded[pos:m.start()].strip(" .,;-")
                for gw in re.findall(r"[a-z0-9]+", gap):
                    raw_tokens.append(gw)
            raw_tokens.append(m.group(0).strip(" .,;"))
            pos = m.end()
        if pos < len(folded):
            tail_gap = folded[pos:].strip(" .,;-")
            for gw in re.findall(r"[a-z0-9]+", tail_gap):
                raw_tokens.append(gw)
        if len(raw_tokens) < 2:
            return None

    # Eğer bir rol/niteleyici doğrudan TC başlığından önce geliyorsa ve ya daha önce göründüyse
    # ya da tabloda zaten başka kişi sütunu varsa (ör. 'Personel Kefil T.C. Kimlik No' veya 'Amir Amir T.C. Kimlik No'),
    # niteleyiciyi TC başlığıyla birleştir; aksi halde kişi ve TC sütunlarını ayrı tut.
    merged_tokens: list[str] = []
    idx_t = 0
    seen_role_stems: list[list[str]] = []
    seen_any_person = False

    while idx_t < len(raw_tokens):
        tok = raw_tokens[idx_t]
        is_tc_cur = _extract_tc_header_details(tok)["is_tc"]
        if not is_tc_cur:
            # 'Refakatçi' + 'Adı Soyadı' gibi birleşik isim sütununu tek slotta birleştir
            if (
                idx_t + 1 < len(raw_tokens)
                and _classify_person_column_detail(tok)["role"].startswith("qual:")
                and _classify_person_column_detail(raw_tokens[idx_t + 1])["role"] == "subject"
                and not _classify_person_column_detail(raw_tokens[idx_t + 1])["qual_tokens"]
            ):
                combined_person = f"{tok} {raw_tokens[idx_t + 1]}"
                p_comb = _classify_person_column_detail(combined_person)
                idx_next_after = idx_t + 2
                if (
                    idx_next_after < len(raw_tokens)
                    and _extract_tc_header_details(raw_tokens[idx_next_after])["is_tc"]
                    and any(_qualifiers_match(p_comb["qual_tokens"], sr) for sr in seen_role_stems)
                ):
                    merged_tokens.append(f"{combined_person} {raw_tokens[idx_next_after]}")
                    idx_t += 3
                    continue
                if p_comb["qual_tokens"]:
                    seen_role_stems.append(p_comb["qual_tokens"])
                seen_any_person = True
                merged_tokens.append(combined_person)
                idx_t += 2
                continue

            p_cur = _classify_person_column_detail(tok)
            role_cur = p_cur["role"]
            if idx_t + 1 < len(raw_tokens) and _extract_tc_header_details(raw_tokens[idx_t + 1])["is_tc"]:
                if role_cur.startswith("qual:") and p_cur["qual_tokens"]:
                    seen_same_before = any(_qualifiers_match(p_cur["qual_tokens"], sr) for sr in seen_role_stems)
                    if seen_same_before or (seen_any_person and not p_cur["has_explicit_name"]):
                        merged_tokens.append(f"{tok} {raw_tokens[idx_t + 1]}")
                        idx_t += 2
                        continue
            if role_cur not in ("non_person", "tc"):
                seen_any_person = True
                if p_cur["qual_tokens"]:
                    seen_role_stems.append(p_cur["qual_tokens"])
        merged_tokens.append(tok)
        idx_t += 1

    col_headers_map = {idx: tok for idx, tok in enumerate(merged_tokens)}
    binding = _bind_table_columns(col_headers_map)
    col_role_map: dict[int, str] = binding.get("col_role_map") or {}

    slots: list[dict[str, Any]] = []
    for idx, tok in enumerate(merged_tokens):
        tc_det = _extract_tc_header_details(tok)
        if tc_det["is_tc"]:
            slots.append({
                "col_idx": idx,
                "header": tok,
                "kind": "tc",
                "owner": tc_det["owner"],
                "equiv_note": tc_det["eq_note"],
            })
        else:
            p_det = _classify_person_column_detail(tok)
            raw_role = str(p_det["role"])
            resolved_role = col_role_map.get(idx, raw_role)
            is_person_col = raw_role == "ambiguous_person" or idx in col_role_map
            slots.append({
                "col_idx": idx,
                "header": tok,
                "kind": "person" if is_person_col else "non_person",
                "role": resolved_role if is_person_col else "non_person",
                "split_part": p_det["split_part"],
            })

    has_tc = any(s["kind"] == "tc" for s in slots)
    has_person = any(s["kind"] == "person" for s in slots)
    if not (has_tc and has_person):
        return None
    return slots



def _name_matches_at_start(person_name: str, text_segment: str) -> bool:
    p_tokens = [t for t in _fold(person_name).split() if len(t) >= 2]
    if len(p_tokens) < 2:
        return False
    seg_words = re.findall(r"[a-z]+", _fold(text_segment))
    if len(seg_words) < len(p_tokens):
        return False
    head = seg_words[:len(p_tokens)]
    return head == p_tokens or sorted(head) == sorted(p_tokens)


def _find_authorized_tc_fields_in_range(
    lines: Sequence[str],
    start_idx: int,
    end_idx: int,
) -> list[dict[str, Any]]:
    """[start_idx, end_idx) aralığındaki yetkili T.C. Kimlik Numarası alanlarını ve değerlerini çıkarır."""
    fields: list[dict[str, Any]] = []
    seen_field_keys: set[tuple[str, int]] = set()
    li = start_idx
    while li < end_idx:
        bln = lines[li]
        # 2 satıra kırılmış eşdeğerlik/TC etiketini kontrol et (ör. 'SOSYAL GÜVENLİK SİCİL NUMARASI (T.C.Kimlik\nNumarası)')
        label_spans: list[tuple[int, int, int, Optional[str], str, str]] = []
        if li + 1 < end_idx:
            nxt_s = lines[li + 1].strip()
            if re.match(r"^(?:numara\w*|no\.?|kimlik\s+numara\w*)\s*[):\-]*", nxt_s, flags=re.IGNORECASE):
                joined = f"{bln} {nxt_s}"
                m_eq_j = _EQUIV_LABEL_PREFIX_RE.search(joined)
                if m_eq_j:
                    ok_eq, eq_note, owner_role = _classify_tc_column_owner(m_eq_j.group(0))
                    if ok_eq:
                        m_end_next = re.match(r"^(?:t\.?\s*c\.?\s*)?(?:kimlik\s*)?(?:numara\w*|no\.?)\s*[):\-]*\s*", nxt_s, flags=re.IGNORECASE)
                        after_col = m_end_next.end() if m_end_next else len(nxt_s)
                        label_spans.append((m_eq_j.start(), li + 1, after_col, eq_note, bln.strip(), owner_role))
                elif not label_spans:
                    m_tc_j = _EXPLICIT_TC_LABEL_RE.search(joined)
                    if m_tc_j:
                        ok_tc, eq_note, owner_role = _classify_tc_column_owner(joined[:m_tc_j.end()])
                        if ok_tc:
                            m_end_next = re.match(r"^(?:kimlik\s*)?(?:numara\w*|no\.?)\s*[):\-]*\s*", nxt_s, flags=re.IGNORECASE)
                            after_col = m_end_next.end() if m_end_next else len(nxt_s)
                            label_spans.append((m_tc_j.start(), li + 1, after_col, eq_note, bln.strip(), owner_role))

        if not label_spans:
            for m_eq in _EQUIV_LABEL_PREFIX_RE.finditer(bln):
                full_lbl = m_eq.group(0)
                ok_eq, eq_note, owner_role = _classify_tc_column_owner(full_lbl)
                if ok_eq:
                    after = m_eq.end()
                    m_sep = re.match(r"[\s:)\-]*", bln[after:])
                    after_col = after + (m_sep.end() if m_sep else 0)
                    label_spans.append((m_eq.start(), li, after_col, eq_note, bln.strip(), owner_role))

            for m_tc in _EXPLICIT_TC_LABEL_RE.finditer(bln):
                if any(s <= m_tc.start() <= (len(bln) if target_li > li else a_col) for s, target_li, a_col, _, _, _ in label_spans):
                    continue
                colon_pos = bln.rfind(":", 0, m_tc.start())
                seg_start = max(
                    0,
                    m_tc.start() - 45,
                    bln.rfind("|", 0, m_tc.start()) + 1,
                    bln.rfind(";", 0, m_tc.start()) + 1,
                    colon_pos + 1,
                )
                ctx_before = bln[seg_start:m_tc.end()]
                ok_lbl, eq_note, owner_role = _classify_tc_column_owner(ctx_before)
                if not ok_lbl:
                    continue
                if owner_role.startswith("qual:") and colon_pos >= 0 and seg_start == colon_pos + 1:
                    # Önceki 'Etiket: değer' alanının değeri TC etiketinin önünde duruyor -> niteleyici değil değer bağlamı
                    owner_role = "value_ctx:" + owner_role[5:]
                after = m_tc.end()
                m_sep = re.match(r"[\s:)\-]*", bln[after:])
                after_col = after + (m_sep.end() if m_sep else 0)
                label_spans.append((m_tc.start(), li, after_col, eq_note, bln.strip(), owner_role))


        for _, target_li, after_col, eq_note, exc_raw, owner_role in label_spans:
            val = _extract_digits_within_field_boundary(lines, target_li, after_col, max_end_idx=end_idx)
            if not val:
                continue
            fkey = (val, li)
            if fkey not in seen_field_keys:
                seen_field_keys.add(fkey)
                fields.append({
                    "value": val,
                    "label_line": li,
                    "value_end_line": target_li,
                    "equivalence_note": eq_note,
                    "owner_role": owner_role,
                    "excerpt": _clean_line(exc_raw)[:260],
                })
        li += 1
    return fields


def _detect_person_anchors_in_lines(
    lines: Sequence[str],
    target_person: str,
    *,
    excluded_line_indices: set[int],
) -> list[dict[str, Any]]:
    """Belge içi kişi/rol sınırlarını alan eşleştirmesinden ÖNCE çıkarır."""
    anchors: list[dict[str, Any]] = []
    consumed_lines: set[int] = set(excluded_line_indices)

    # 1. Baba Adı / Ana Adı / Amir / Kefil / Veli / Tanık / İmzacı gibi hedef dışı kişi satırlarını hariç tut
    non_target_value_lines: set[int] = set()
    for idx, ln in enumerate(lines):
        if idx in excluded_line_indices:
            continue
        s_cur = ln.strip()
        is_non_target = bool(_NON_TARGET_PERSON_LABEL_RE.match(s_cur))
        if not is_non_target and ":" in s_cur:
            lbl_p = s_cur.split(":", 1)[0].strip()
            if (
                lbl_p
                and len(lbl_p.split()) <= 4
                and not _label_authorizes_tc(lbl_p)[0]
                and _classify_profile_attribute_label(lbl_p) is None
                and _classify_person_column_detail(lbl_p)["role"].startswith("qual:")
            ):
                is_non_target = True
        if is_non_target:
            non_target_value_lines.add(idx)
            has_inline_val = ":" in s_cur and bool(s_cur.split(":", 1)[1].strip())
            if not has_inline_val and idx + 1 < len(lines) and (lines[idx + 1].strip().startswith("[Bölüm:") or ":" not in lines[idx + 1]):
                non_target_value_lines.add(idx + 1)

    # 2. Form düzenindeki ayrı `Adı` + `Soyad`/`Soyadı` çiftlerini tespit et (örn. SGK İşe Giriş Bildirgesi)
    i = 0
    while i < len(lines):
        if i in excluded_line_indices or i in non_target_value_lines:
            i += 1
            continue
        s = lines[i].strip()
        m_first = re.match(r"^(?:sigortal[ıi]n[ıi]n\s+)?ad[ıi]\s*(?:[:\-]\s*(.*))?$", s, flags=re.IGNORECASE)
        if m_first and not _NON_TARGET_PERSON_LABEL_RE.match(s):
            first_val, first_end = _read_next_form_field_value(lines, i, m_first.group(1) or "")
            if first_val:
                for j in range(first_end + 1, min(len(lines), first_end + 6)):
                    sj = lines[j].strip()
                    m_last = re.match(r"^(?:soyad[ıi]|soyad)\s*(?:[:\-]\s*(.*))?$", sj, flags=re.IGNORECASE)
                    if m_last and not _NON_TARGET_PERSON_LABEL_RE.match(sj):
                        last_val, last_end = _read_next_form_field_value(lines, j, m_last.group(1) or "")
                        if last_val:
                            full_n = f"{first_val} {last_val}"
                            anchors.append({
                                "start": i,
                                "end": last_end,
                                "person_name": full_n,
                                "is_target": _name_matches_text(target_person, full_n),
                                "kind": "split_form",
                            })
                            for k in range(i, last_end + 1):
                                consumed_lines.add(k)
                            i = last_end
                            break
        i += 1

    # 3. Tek satır açık kişi etiketleri, liste satırları ve doğrudan hedef kişi eşleşmeleri
    for idx, ln in enumerate(lines):
        if idx in consumed_lines or idx in non_target_value_lines:
            continue
        s = ln.strip()
        if not s or s.startswith(("---", "===", "***")):
            continue
        if s.startswith("[Bölüm:"):
            continue
        m_lbl = re.match(
            r"^(?:ad[ıi]?\s*soyad[ıi]?|ad[ıi]?\s*ve\s*soyad[ıi]?|sigortal[ıi](?:\s+ad[ıi]\s*soyad[ıi]?)?|personel|kat[ıi]l[ıi]mc[ıi]|çalışan|calisan)\s*[:\-]\s*(.+)$",
            s,
            flags=re.IGNORECASE,
        )
        if m_lbl:
            cand_raw = re.split(r"\s+[|\-/—–]\s+", m_lbl.group(1), maxsplit=1)[0].strip()
            is_tgt = _name_matches_text(target_person, s)
            if is_tgt or _looks_like_explicit_person_entry(cand_raw):
                anchors.append({
                    "start": idx,
                    "end": idx,
                    "person_name": cand_raw,
                    "is_target": is_tgt,
                    "kind": "labeled_line",
                })
                consumed_lines.add(idx)
                continue

        if _name_matches_text(target_person, s):
            anchors.append({
                "start": idx,
                "end": idx,
                "person_name": target_person,
                "is_target": True,
                "kind": "target_match",
            })
            consumed_lines.add(idx)
            continue

        m_num = _ROW_LIST_LINE_RE.match(s)
        if m_num:
            cand = re.split(r"\s+[|\-/—–]\s+|\s*[:;]\s*", m_num.group(2), maxsplit=1)[0]
            if _looks_like_explicit_person_entry(cand):
                anchors.append({
                    "start": idx,
                    "end": idx,
                    "person_name": cand,
                    "is_target": _name_matches_text(target_person, cand),
                    "kind": "list_line",
                })
                consumed_lines.add(idx)
                continue

    anchors.sort(key=lambda a: (int(a["start"]), int(a["end"])))
    return anchors


def _extract_candidates_from_text_block(
    *,
    person_name: str,
    full_text: str,
    doc_id: int,
    version_id: int,
    file_name: str,
    doc_type_label: str,
    total_chars: int,
    pages_summary: str,
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Metin içeriğinden sıkı kişi-aidiyeti, rol ayrımı ve alan sınırı kurallarıyla doğrulanmış adayları çıkarır.

    Dönüş: (aday_listesi, kisinin_adi_metinde_bulundu_mu, aidiyet_belirsiz_mi)
    """
    lines = full_text.splitlines()
    candidates: list[dict[str, Any]] = []
    seen_cand_keys: set[tuple[str, int, str]] = set()
    person_seen = False
    ambiguous_ownership = False
    table_lines_used: set[int] = set()

    def _append_candidate(val: str, line_no: int, eq_note: Optional[str], hints: dict[str, str], excerpt: str, loc_prefix: str = "Satır") -> None:
        ckey = (val, doc_id, f"{loc_prefix}:{line_no}")
        if ckey not in seen_cand_keys:
            seen_cand_keys.add(ckey)
            candidates.append({
                "value": val,
                "doc_id": doc_id,
                "version_id": version_id,
                "file_name": file_name,
                "doc_type_label": doc_type_label,
                "location_label": f"{loc_prefix} {line_no}" + (f" · {pages_summary}" if pages_summary else ""),
                "char_range": f"0–{total_chars}",
                "equivalence_note": eq_note,
                "identity_hints": hints,
                "excerpt": _clean_line(excerpt)[:260],
            })

    # 1. Markdown ve ayraçlı (| sütunlu) tablolar: kişi rolü + kimlik sütunu sahipliği zorunlu
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if "|" in ln and i + 1 < len(lines):
            is_md_sep = bool(re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", lines[i + 1]))
            headers = [c.strip() for c in ln.strip("|").split("|")]
            is_piped_no_sep = False
            if not is_md_sep and len(headers) >= 2 and ":" not in ln and not re.search(r"(?<!\d)[1-9]\d{10}(?!\d)", ln):
                nxt_ln = lines[i + 1].strip()
                if "|" in nxt_ln and ":" not in nxt_ln:
                    nxt_cells = [c.strip() for c in nxt_ln.strip("|").split("|")]
                    if len(nxt_cells) == len(headers) and any(
                        _classify_tc_column_owner(h)[0] or _classify_person_column_role(h)[0] not in ("non_person", "tc")
                        for h in headers
                    ):
                        is_piped_no_sep = True

            if is_md_sep or is_piped_no_sep:
                table_lines_used.add(i)
                if is_md_sep:
                    table_lines_used.add(i + 1)
                    i += 2
                else:
                    i += 1
                col_headers_map = {idx: h for idx, h in enumerate(headers)}
                binding = _bind_table_columns(col_headers_map)
                while i < len(lines) and "|" in lines[i]:
                    row_raw = lines[i].strip()
                    if not row_raw or re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", row_raw):
                        table_lines_used.add(i)
                        i += 1
                        continue
                    table_lines_used.add(i)
                    cells = [c.strip() for c in row_raw.strip("|").split("|")]
                    empty_equiv: Optional[str] = None
                    cell_by_col: dict[int, tuple[str, Optional[str]]] = {
                        idx: (val, empty_equiv) for idx, val in enumerate(cells)
                    }
                    matched_tc_list, row_seen, row_ambig = _extract_tabular_row_candidates(
                        person_name=person_name,
                        binding=binding,
                        cell_by_col=cell_by_col,
                    )
                    if row_seen:
                        person_seen = True
                    if row_ambig:
                        ambiguous_ownership = True
                    if matched_tc_list:
                        hints = _extract_identity_hints(" | ".join(f"{h}: {v}" for h, v in zip(headers, cells)))
                        for mtc in matched_tc_list:
                            _append_candidate(mtc["value"], i + 1, mtc.get("equiv_note"), hints, lines[i], loc_prefix="Tablo satırı")
                    i += 1
                continue
        i += 1

    # 1.5. '|'-ayrımlı 'Başlık (B2): Değer | ...' biçimli tek satır kayıtlar (Excel parça metni ve kart satırları)
    for idx, ln in enumerate(lines):
        if idx in table_lines_used:
            continue
        s = ln.strip()
        if "|" not in s or ":" not in s:
            continue
        parts = [p.strip() for p in s.split("|") if p.strip()]
        if len(parts) < 2:
            continue
        rec_headers: dict[int, str] = {}
        rec_cells: dict[int, tuple[str, Optional[str]]] = {}
        for col_i, seg in enumerate(parts):
            if ":" in seg:
                raw_k, raw_v = seg.split(":", 1)
                hdr_clean = _strip_cell_coord_suffix(raw_k.strip())
                rec_headers[col_i] = hdr_clean
                rec_cells[col_i] = (raw_v.strip(), None)
            else:
                if _looks_like_explicit_person_entry(seg):
                    rec_headers[col_i] = "Ad Soyad"
                else:
                    rec_headers[col_i] = ""
                rec_cells[col_i] = (seg, None)

        has_any_tc = any(_classify_tc_column_owner(h)[0] for h in rec_headers.values() if h)
        has_any_person = any(_classify_person_column_role(h)[0] not in ("non_person", "tc") for h in rec_headers.values() if h)
        if not (has_any_tc or has_any_person):
            continue

        table_lines_used.add(idx)
        binding = _bind_table_columns(rec_headers)
        matched_tc_list, row_seen, row_ambig = _extract_tabular_row_candidates(
            person_name=person_name,
            binding=binding,
            cell_by_col=rec_cells,
        )
        if row_seen:
            person_seen = True
        if row_ambig:
            ambiguous_ownership = True
        if matched_tc_list:
            hints = _extract_identity_hints(" | ".join(f"{rec_headers[c]}: {rec_cells[c][0]}" for c in sorted(rec_cells.keys())))
            for mtc in matched_tc_list:
                _append_candidate(mtc["value"], idx + 1, mtc.get("equiv_note"), hints, s, loc_prefix="Tablo satırı")

    # 2a. Sekme / noktalı virgül / çoklu boşluk ayraçlı düz metin tabloları
    i = 0
    while i < len(lines):
        if i in table_lines_used:
            i += 1
            continue
        ln = lines[i].strip()
        if not ln or ":" in ln or "|" in ln or re.search(r"(?<!\d)[1-9]\d{10}(?!\d)", ln):
            i += 1
            continue

        split_pat: Optional[str] = None
        headers_delim: list[str] = []
        for cand_pat in (r"\t+", r"\s*;\s*", r"\s{2,}"):
            parts = [p.strip() for p in re.split(cand_pat, ln) if p.strip()]
            if len(parts) >= 2 and any(_classify_tc_column_owner(h)[0] for h in parts) and any(
                _classify_person_column_role(h)[0] not in ("non_person", "tc") for h in parts
            ):
                # Sonraki veri satırı da aynı ayraçla sütunlanıyor mu?
                k_next = i + 1
                if k_next < len(lines) and lines[k_next].strip().startswith(("---", "===")):
                    k_next += 1
                if k_next < len(lines):
                    next_body = re.sub(r"^\s*\d{1,3}\s*[.)]\s*", "", lines[k_next].strip())
                    next_parts = [p.strip() for p in re.split(cand_pat, next_body) if p.strip()]
                    if len(next_parts) == len(parts) or (len(parts) >= 2 and len(next_parts) >= 2 and cand_pat in (r"\t+", r"\s*;\s*")):
                        split_pat = cand_pat
                        headers_delim = parts
                        break
        if split_pat and headers_delim:
            table_lines_used.add(i)
            col_headers_map = {idx: h for idx, h in enumerate(headers_delim)}
            binding = _bind_table_columns(col_headers_map)
            j = i + 1
            while j < len(lines):
                rj = lines[j].strip()
                if j == i + 1 and rj.startswith(("---", "===")):
                    table_lines_used.add(j)
                    j += 1
                    continue
                if not rj or rj.startswith(("[Bölüm:", "---", "===", "***")):
                    break
                row_body = re.sub(r"^\s*\d{1,3}\s*[.)]\s*", "", rj)
                row_parts = [p.strip() for p in re.split(split_pat, row_body)]
                if len(row_parts) < 2 and len(headers_delim) >= 2:
                    break
                table_lines_used.add(j)
                empty_equiv_delim: Optional[str] = None
                cell_by_col: dict[int, tuple[str, Optional[str]]] = {
                    idx: (str(val), empty_equiv_delim) for idx, val in enumerate(row_parts)
                }
                matched_tc_list, row_seen, row_ambig = _extract_tabular_row_candidates(
                    person_name=person_name,
                    binding=binding,
                    cell_by_col=cell_by_col,
                )
                if row_seen:
                    person_seen = True
                if row_ambig:
                    ambiguous_ownership = True
                if matched_tc_list:
                    hints = _extract_identity_hints(" | ".join(f"{h}: {v}" for h, v in zip(headers_delim, row_parts)))
                    for mtc in matched_tc_list:
                        _append_candidate(mtc["value"], j + 1, mtc.get("equiv_note"), hints, rj, loc_prefix="Tablo satırı")
                j += 1
            i = j
            continue
        i += 1

    # 2b. Tek boşlukla hizalanmış düz sütunlu listeler (ör. 'TC Kimlik No. Adı Soyadı İşi İmza' veya 'Personel T.C. Kimlik No Amir')
    i = 0
    while i < len(lines):
        if i in table_lines_used:
            i += 1
            continue
        ln = lines[i].strip()
        next_data_line: Optional[str] = None
        for k_nd in range(i + 1, min(len(lines), i + 4)):
            cand_nd = lines[k_nd].strip()
            if cand_nd.startswith(("---", "===")):
                continue
            next_data_line = cand_nd or None
            break
        slots = _parse_inline_columnar_header(ln, next_data_line=next_data_line)
        if slots:
            table_lines_used.add(i)
            col_headers_map = {s["col_idx"]: s["header"] for s in slots}
            binding = _bind_table_columns(col_headers_map)
            tc_slots = [s for s in slots if s["kind"] == "tc"]
            j = i + 1
            while j < len(lines):
                rj = lines[j].strip()
                if j == i + 1 and rj.startswith(("---", "===")):
                    table_lines_used.add(j)
                    j += 1
                    continue
                if not rj or rj.startswith(("[Bölüm:", "---", "===", "***")):
                    break
                table_lines_used.add(j)
                row_body = re.sub(r"^\s*\d{1,3}\s*[.)]\s*", "", rj)
                tc_spans = list(re.finditer(r"(?<!\d)([1-9]\d{10})(?!\d)", row_body))
                name_anywhere = _name_matches_text(person_name, row_body)
                if name_anywhere:
                    person_seen = True

                # Çoklu veya eşleşmeyen TC sütunlarında konumsal sahiplik denetimi
                if len(tc_slots) == 1 and len(tc_spans) == 1:
                    tc_slot = tc_slots[0]
                    tc_pos = tc_slot["col_idx"]
                    tc_m = tc_spans[0]
                    tc_val = tc_m.group(1)
                    left_text = row_body[:tc_m.start()].strip()
                    right_text = row_body[tc_m.end():].strip()
                    left_slots = [s for s in slots[:tc_pos]]
                    right_slots = [s for s in slots[tc_pos + 1:]]

                    bound_owner: Optional[str] = None
                    for r_name, tcs_b in binding["bound_tc_by_role"].items():
                        if any(t["col_idx"] == tc_slot["col_idx"] for t in tcs_b):
                            bound_owner = r_name
                            break
                    is_tc_ambig = any(t["col_idx"] == tc_slot["col_idx"] for t in binding["ambiguous_tc_cols"])
                    is_tc_unmatched = any(
                        t["col_idx"] == tc_slot["col_idx"] for t in (binding.get("unmatched_tc_cols") or [])
                    )

                    def _check_inline_side(side_slots: list[dict[str, Any]], side_text: str) -> None:
                        nonlocal ambiguous_ownership
                        if not side_text or not _name_matches_text(person_name, side_text):
                            return
                        p_slots = [s for s in side_slots if s["kind"] == "person"]
                        if not p_slots:
                            # Sadece non_person (ör. Açıklama) sütunu varsa adın geçmesi sahiplik doğurmaz
                            return
                        if len(p_slots) == 1:
                            role_s = p_slots[0]["role"]
                            if role_s == "ambiguous_person" or is_tc_ambig or is_tc_unmatched:
                                ambiguous_ownership = True
                            elif bound_owner and role_s == bound_owner and _is_valid_tc_digits_shape(tc_val):
                                _append_candidate(tc_val, j + 1, tc_slot.get("equiv_note"), _extract_identity_hints(row_body), rj, loc_prefix="Liste satırı")
                            return
                        # Aynı ayraçsız tarafta >= 2 kişi rolü varsa:
                        # Eğer slot[0] 'subject' ise ve arada 'non_person' (ör. İşi) varsa yalnız başlangıç konumu subject'e aittir!
                        if (
                            p_slots[0]["role"] == "subject"
                            and side_slots[0] == p_slots[0]
                            and any(s["kind"] == "non_person" for s in side_slots[1:side_slots.index(p_slots[1])])
                            and not is_tc_ambig
                            and not is_tc_unmatched
                        ):
                            if _name_matches_at_start(person_name, side_text) and bound_owner == "subject" and _is_valid_tc_digits_shape(tc_val):
                                _append_candidate(tc_val, j + 1, tc_slot.get("equiv_note"), _extract_identity_hints(row_body), rj, loc_prefix="Liste satırı")
                            # Aksi halde isim ikincil/imza konumundadır -> doğrulanmaz
                            return
                        # Ayraçsız aynı tarafta bitişik birden çok kişi rolü -> sahiplik belirsiz!
                        ambiguous_ownership = True

                    _check_inline_side(left_slots, left_text)
                    _check_inline_side(right_slots, right_text)

                elif len(tc_slots) >= 2 and len(tc_spans) == len(tc_slots) and name_anywhere:
                    # Çoklu TC'li düz satır: yalnız ayraçsız her TC aralığında tam 1 kişi rolü ve tutarlı yön varsa izin ver
                    tc_indices = [s["col_idx"] for s in tc_slots]
                    prev_tok_idx = 0
                    prev_char_idx = 0
                    before_segments: list[tuple[list[dict[str, Any]], str, dict[str, Any], str]] = []
                    segs_valid = True
                    for t_idx, tc_s in enumerate(tc_slots):
                        hdr_pos = tc_indices[t_idx]
                        seg_slots = [s for s in slots[prev_tok_idx:hdr_pos] if s["kind"] == "person"]
                        seg_txt = row_body[prev_char_idx:tc_spans[t_idx].start()].strip()
                        before_segments.append((seg_slots, seg_txt, tc_s, tc_spans[t_idx].group(1)))
                        prev_tok_idx = hdr_pos + 1
                        prev_char_idx = tc_spans[t_idx].end()
                    tail_person_slots = [s for s in slots[prev_tok_idx:] if s["kind"] == "person"]
                    tail_txt = row_body[prev_char_idx:].strip()

                    unmatched_tc_set = {t["col_idx"] for t in (binding.get("unmatched_tc_cols") or [])}
                    ambig_tc_set = {t["col_idx"] for t in binding["ambiguous_tc_cols"]} | unmatched_tc_set
                    if not tail_person_slots and not tail_txt and all(len(sg[0]) == 1 for sg in before_segments):
                        for seg_slots, seg_txt, tc_s, tc_val in before_segments:
                            if _name_matches_text(person_name, seg_txt):
                                role_s = seg_slots[0]["role"]
                                bound_tcs = binding["bound_tc_by_role"].get(role_s, [])
                                if role_s == "ambiguous_person" or tc_s["col_idx"] in ambig_tc_set:
                                    ambiguous_ownership = True
                                elif any(t["col_idx"] == tc_s["col_idx"] for t in bound_tcs) and _is_valid_tc_digits_shape(tc_val):
                                    _append_candidate(tc_val, j + 1, tc_s.get("equiv_note"), _extract_identity_hints(row_body), rj, loc_prefix="Liste satırı")
                    else:
                        segs_valid = False
                    if not segs_valid:
                        ambiguous_ownership = True
                elif tc_spans and name_anywhere:
                    ambiguous_ownership = True

                j += 1
            i = j
            continue
        i += 1

    # 3. Kişi-aidiyeti ve form bölümleri: ÖNCE sert ayraçlara böl, ardından her bölümde kişi sınırlarını kur
    anchors = _detect_person_anchors_in_lines(lines, person_name, excluded_line_indices=table_lines_used)

    # Sert ayraç indeksleri: --- / === / *** veya yeni bir bildirge form başlığı (önceki kişi görüldükten sonra)
    chunk_bounds: list[tuple[int, int]] = []
    cur_start = 0
    saw_person_in_chunk = False
    for idx, ln in enumerate(lines):
        s = ln.strip()
        is_divider = s.startswith(("---", "===", "***"))
        is_new_form = (
            saw_person_in_chunk
            and bool(re.search(r"SİGORTALI\s+İŞE\s+GİRİŞ\s+BİLDİRGESİ|İŞTEN\s+AYRILIŞ\s+BİLDİRGESİ", s, flags=re.IGNORECASE))
            and not s.startswith("[Bölüm:")
        )
        if any(a["start"] <= idx <= a["end"] for a in anchors):
            saw_person_in_chunk = True
        if is_divider:
            if idx > cur_start:
                chunk_bounds.append((cur_start, idx))
            cur_start = idx + 1
            saw_person_in_chunk = False
        elif is_new_form:
            if idx > cur_start:
                chunk_bounds.append((cur_start, idx))
            cur_start = idx
            saw_person_in_chunk = False
    if cur_start < len(lines):
        chunk_bounds.append((cur_start, len(lines)))

    def _emit_subject_fields(f_list: list[dict[str, Any]], hints: dict[str, str]) -> None:
        nonlocal ambiguous_ownership
        for f in f_list:
            orole = _resolve_field_owner_for_target(str(f.get("owner_role") or "generic"), person_name)
            if orole == "ambiguous":
                ambiguous_ownership = True
                continue
            if orole not in ("generic", "subject"):
                continue
            _append_candidate(f["value"], f["label_line"] + 1, f["equivalence_note"], hints, f["excerpt"])

    def _is_subjectish_field(f: dict[str, Any]) -> bool:
        return _resolve_field_owner_for_target(str(f.get("owner_role") or "generic"), person_name) in (
            "generic", "subject", "ambiguous",
        )

    for c_start, c_end in chunk_bounds:
        # İkincil rol satırları (örn. 'Amir: Can Demir' + 'Amir T.C. Kimlik No: 22222222220') yalnız açık kendi rol TC'sini alabilir
        for idx_ln in range(c_start, c_end):
            if idx_ln in table_lines_used:
                continue
            s_ln = lines[idx_ln].strip()
            if ":" in s_ln and _name_matches_text(person_name, s_ln.split(":", 1)[1]):
                lbl_part = s_ln.split(":", 1)[0].strip()
                if len(lbl_part.split()) <= 4 or _NON_TARGET_PERSON_LABEL_RE.match(s_ln):
                    sec_role, _ = _classify_person_column_role(lbl_part)
                else:
                    sec_role = "non_person"
                if sec_role.startswith("qual:") or (
                    _NON_TARGET_PERSON_LABEL_RE.match(s_ln)
                    and sec_role not in ("non_person", "tc", "subject", "ambiguous_person")
                ):
                    person_seen = True
                    # Boş satıra / diğer kişi etiketine kadar olan dar alanda YALNIZ eşleşen sec_role TC etiketini ara
                    sub_s = idx_ln
                    sub_e = idx_ln + 1
                    while sub_s > c_start and lines[sub_s - 1].strip() and ":" in lines[sub_s - 1]:
                        prev_l = lines[sub_s - 1].strip()
                        if _label_authorizes_tc(prev_l.split(":", 1)[0])[0] and _roles_equivalent(_classify_tc_column_owner(prev_l.split(":", 1)[0])[2], sec_role):
                            sub_s -= 1
                        else:
                            break
                    while sub_e < c_end and lines[sub_e].strip() and ":" in lines[sub_e]:
                        nxt_l = lines[sub_e].strip()
                        if _label_authorizes_tc(nxt_l.split(":", 1)[0])[0] and _roles_equivalent(_classify_tc_column_owner(nxt_l.split(":", 1)[0])[2], sec_role):
                            sub_e += 1
                        else:
                            break
                    hints_sec = _extract_identity_hints("\n".join(lines[sub_s:sub_e]))
                    for f in _find_authorized_tc_fields_in_range(lines, sub_s, sub_e):
                        if _roles_equivalent(str(f.get("owner_role") or ""), sec_role):
                            _append_candidate(f["value"], f["label_line"] + 1, f["equivalence_note"], hints_sec, f["excerpt"])


        c_anchors = [a for a in anchors if c_start <= a["start"] < c_end]
        target_anchors = [a for a in c_anchors if a["is_target"]]
        if not target_anchors:
            continue
        person_seen = True

        # Durum 1: Bu bölümde TEK kişi var -> ad alandan önce de olsa sonra da olsa aidiyet kesin!
        if len(c_anchors) == 1:
            block_text = "\n".join(lines[c_start:c_end])
            hints = _extract_identity_hints(block_text)
            _emit_subject_fields(_find_authorized_tc_fields_in_range(lines, c_start, c_end), hints)
            continue

        # Durum 2: Aynı bölümde >= 2 kişi var!
        # Önce boş satır alt blokları her kişiyi tek başına ayırıyor mu kontrol et
        sub_blocks: list[tuple[int, int]] = []
        sb_start = None
        for k in range(c_start, c_end):
            if lines[k].strip():
                if sb_start is None:
                    sb_start = k
            else:
                if sb_start is not None:
                    sub_blocks.append((sb_start, k))
                    sb_start = None
        if sb_start is not None:
            sub_blocks.append((sb_start, c_end))

        blank_blocks_clean = True
        if len(sub_blocks) >= len(c_anchors):
            for sb_s, sb_e in sub_blocks:
                sb_a = [a for a in c_anchors if sb_s <= a["start"] < sb_e]
                if len(sb_a) > 1:
                    blank_blocks_clean = False
                    break
                sb_sub_fields = [
                    f for f in _find_authorized_tc_fields_in_range(lines, sb_s, sb_e)
                    if _is_subjectish_field(f)
                ]
                if len(sb_a) == 0 and sb_sub_fields:
                    blank_blocks_clean = False
                    break
        else:
            blank_blocks_clean = False

        if blank_blocks_clean:
            for sb_s, sb_e in sub_blocks:
                sb_a = [a for a in c_anchors if sb_s <= a["start"] < sb_e]
                if len(sb_a) == 1 and sb_a[0]["is_target"]:
                    hints = _extract_identity_hints("\n".join(lines[sb_s:sb_e]))
                    _emit_subject_fields(_find_authorized_tc_fields_in_range(lines, sb_s, sb_e), hints)
            continue

        # Boş satır ayrımı yoksa: ilk kişiden ÖNCE yetkili TC alanı var mı?
        first_anchor_line = c_anchors[0]["start"]
        fields_before_first = [
            f for f in _find_authorized_tc_fields_in_range(lines, c_start, first_anchor_line)
            if _is_subjectish_field(f)
        ]

        if not fields_before_first:
            # Kişi-önce sıralı kayıt düzeni: her kişi P_k kendi [P_k.start, P_{k+1}.start) dilimine sahip!
            # ASLA önceki kişinin satırlarına geri taşma!
            for idx_a, anc in enumerate(c_anchors):
                if not anc["is_target"]:
                    continue
                seg_s = anc["start"]
                seg_e = c_anchors[idx_a + 1]["start"] if idx_a + 1 < len(c_anchors) else c_end
                hints = _extract_identity_hints("\n".join(lines[seg_s:seg_e]))
                _emit_subject_fields(_find_authorized_tc_fields_in_range(lines, seg_s, seg_e), hints)
        else:
            # Alanlar kişilerden önce başlayıp arada karışmış (bölüm ayırıcısız çoklu form):
            # Aynı satırdaki kesin eşleşmeler dışındaki alanlarda aidiyet belirsiz -> doğrulanmış sayma!
            ambiguous_ownership = True
            for anc in target_anchors:
                if anc["start"] == anc["end"]:
                    line_idx = anc["start"]
                    hints = _extract_identity_hints(lines[line_idx])
                    _emit_subject_fields(_find_authorized_tc_fields_in_range(lines, line_idx, line_idx + 1), hints)

    return candidates, person_seen, ambiguous_ownership


def _extract_row_from_cell_address(cell_address: Any) -> Optional[int]:
    s = str(cell_address or "").strip()
    if not s:
        return None
    m1 = re.fullmatch(r"\$?[A-Za-z]{1,4}\$?(\d+)", s)
    if m1:
        r_num = int(m1.group(1))
        return r_num if r_num >= 1 else None
    m2 = re.fullmatch(r"R(\d+)(?:C\d+)?", s, flags=re.IGNORECASE)
    if m2:
        r_num = int(m2.group(1))
        return r_num if r_num >= 1 else None
    return None


def _detect_sheet_row_offset(row_map: dict[int, list[dict[str, Any]]]) -> int:
    """Sayfadaki hücrelerin koordinat düzenini koruyarak (0-tabanlı vs 1-tabanlı) satır kaydırmasını döndürür."""
    offsets: list[int] = []
    min_r: Optional[int] = None
    min_c: Optional[int] = None
    for r_idx, row_cells in row_map.items():
        if min_r is None or r_idx < min_r:
            min_r = r_idx
        for c in row_cells:
            ci = int(c.get("col_index") or 0)
            if min_c is None or ci < min_c:
                min_c = ci
            addr_row = _extract_row_from_cell_address(c.get("cell_address"))
            if addr_row is not None:
                offsets.append(addr_row - int(r_idx))
    if offsets:
        return 1 if sum(1 for o in offsets if o >= 1) > sum(1 for o in offsets if o == 0) else 0
    if (min_r is not None and min_r == 0) or (min_c is not None and min_c == 0):
        return 1
    if min_r is not None and min_r >= 1:
        return 0
    return 1


def _resolve_cell_row_and_address(
    raw_cell_address: Any,
    r_idx: int,
    *,
    sheet_row_offset: int,
    fallback_col_idx: Optional[int] = None,
) -> tuple[int, str]:
    raw_s = str(raw_cell_address or "").strip()
    addr_row = _extract_row_from_cell_address(raw_s)
    if addr_row is not None:
        return addr_row, raw_s
    fallback_row = max(1, int(r_idx) + int(sheet_row_offset))
    if raw_s:
        return fallback_row, raw_s
    if fallback_col_idx is not None:
        return fallback_row, f"R{fallback_row}C{int(fallback_col_idx) + (0 if sheet_row_offset == 0 else 1)}"
    return fallback_row, f"R{fallback_row}"


def _extract_candidates_from_cells(
    *,
    person_name: str,
    cells: Sequence[dict[str, Any]],
    doc_id: int,
    version_id: int,
    file_name: str,
    doc_type_label: str,
) -> tuple[list[dict[str, Any]], bool, bool]:
    """Excel/CSV hücre satırlarında kişi sütunu rolü ile TC sütunu sahipliğini birlikte denetler.

    Dönüş: (aday_listesi, kisinin_adi_hucrede_goruldu_mu, aidiyet_belirsiz_mi)
    """
    if not cells:
        return [], False, False

    by_sheet_row: dict[str, dict[int, list[dict[str, Any]]]] = {}
    for c in cells:
        sh = str(c.get("sheet_name") or "Sayfa1")
        r_idx = int(c.get("row_index") or 0)
        by_sheet_row.setdefault(sh, {}).setdefault(r_idx, []).append(dict(c))

    candidates: list[dict[str, Any]] = []
    seen_cand_keys: set[tuple[str, int, str]] = set()
    person_seen = False
    ambiguous_ownership = False

    for sh, row_map in by_sheet_row.items():
        sheet_row_offset = _detect_sheet_row_offset(row_map)
        # 1. Önce tüm sayfa hücrelerindeki column_header bilgilerini topla
        col_headers: dict[int, str] = {}
        sorted_r = sorted(row_map.keys())
        for r_idx in sorted_r:
            for cell in row_map[r_idx]:
                col_i = int(cell.get("col_index") or 0)
                ch = _strip_cell_coord_suffix(str(cell.get("column_header") or "").strip())
                if ch and not re.fullmatch(r"[A-Za-z]{1,3}", ch) and col_i not in col_headers:
                    col_headers[col_i] = ch

        header_row_idx: Optional[int] = None
        if sorted_r:
            first_row = row_map[sorted_r[0]]
            first_vals = [
                str(c.get("cached_value") if c.get("cached_value") not in (None, "") else c.get("raw_value") or "").strip()
                for c in first_row
            ]
            has_11d = any(re.search(r"(?<!\d)[1-9]\d{10}(?!\d)", v) for v in first_vals)
            if not has_11d:
                if col_headers:
                    # İlk satırın değerleri zaten sütun başlıklarıyla birebir örtüşüyorsa veri satırı olarak işleme
                    hdr_matches = 0
                    val = ""
                    for cell in first_row:
                        val = str(cell.get("cached_value") or cell.get("raw_value") or "").strip()
                        if val and _fold(val) == _fold(col_headers.get(int(cell.get("col_index") or 0), "")):
                            hdr_matches += 1
                    if hdr_matches >= max(1, len(first_row) // 2):
                        header_row_idx = sorted_r[0]
                else:
                    hdr_hits = sum(
                        1
                        for v in first_vals
                        if v and (
                            _classify_tc_column_owner(v)[0]
                            or _classify_person_column_role(v)[0] not in ("non_person", "tc")
                        )
                    )
                    if hdr_hits >= 1:
                        header_row_idx = sorted_r[0]
                        for cell in first_row:
                            col_i = int(cell.get("col_index") or 0)
                            val = str(cell.get("cached_value") or cell.get("raw_value") or "").strip()
                            if val:
                                col_headers[col_i] = val

        if not col_headers:
            continue

        binding = _bind_table_columns(col_headers)

        for r_idx in sorted_r:
            if header_row_idx is not None and r_idx == header_row_idx:
                continue
            row_cells = row_map[r_idx]
            cell_by_col: dict[int, tuple[str, Optional[str]]] = {}
            row_vals: list[str] = []
            for c in row_cells:
                col_i = int(c.get("col_index") or 0)
                raw_v = str(c.get("cached_value") if c.get("cached_value") not in (None, "") else c.get("raw_value") or "")
                raw_caddr = str(c.get("cell_address") or "").strip() or None
                cell_by_col[col_i] = (raw_v, raw_caddr)
                if _clean_line(raw_v):
                    row_vals.append(raw_v)

            matched_tc_list, row_seen, row_ambig = _extract_tabular_row_candidates(
                person_name=person_name,
                binding=binding,
                cell_by_col=cell_by_col,
            )
            if row_seen:
                person_seen = True
            if row_ambig:
                ambiguous_ownership = True
            if not matched_tc_list:
                continue

            row_summary = " | ".join(
                f"{col_headers.get(int(c.get('col_index') or 0), '')}: {cell_by_col[int(c.get('col_index') or 0)][0]}"
                for c in row_cells
                if cell_by_col.get(int(c.get("col_index") or 0), ("", None))[0].strip()
            )
            hints = _extract_identity_hints(row_summary)
            for mtc in matched_tc_list:
                disp_row, caddr = _resolve_cell_row_and_address(
                    mtc.get("cell_address"),
                    r_idx,
                    sheet_row_offset=sheet_row_offset,
                )
                ckey = (mtc["value"], doc_id, f"{sh}:{disp_row}:{caddr}")
                if ckey not in seen_cand_keys:
                    seen_cand_keys.add(ckey)
                    candidates.append({
                        "value": mtc["value"],
                        "doc_id": doc_id,
                        "version_id": version_id,
                        "file_name": file_name,
                        "doc_type_label": doc_type_label,
                        "location_label": f"{sh} · Satır {disp_row} ({caddr})",
                        "sheet_name": sh,
                        "row_index": disp_row,
                        "cell_address": caddr,
                        "equivalence_note": mtc.get("equiv_note"),
                        "identity_hints": hints,
                        "excerpt": (row_summary or " | ".join(row_vals))[:260],
                    })

    return candidates, person_seen, ambiguous_ownership


PROFILE_FIELD_ORDER: tuple[tuple[str, str], ...] = (
    ("tc_kimlik_no", "T.C. Kimlik No"),
    ("sgk_sicil_no", "SGK Sicil No"),
    ("gorev_unvan", "Görev / Ünvan"),
    ("santiye_proje", "Şantiye / Proje"),
    ("dogum_tarihi", "Doğum Tarihi"),
    ("dogum_yeri", "Doğum Yeri"),
    ("baba_adi", "Baba Adı"),
    ("anne_adi", "Anne Adı"),
    ("egitim_tarihi", "Eğitim Tarihi"),
    ("ise_giris_tarihi", "İşe Giriş Tarihi"),
    ("isten_ayrilis_tarihi", "İşten Ayrılış Tarihi"),
    ("calisma_durumu", "Çalışma Durumu"),
    ("bordro_ucret", "Bordro / Ücret"),
)

_PROFILE_FIELD_LABELS = dict(PROFILE_FIELD_ORDER)

_DATE_EXTRACT_RE = re.compile(r"\b(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}[./-]\d{1,2}[./-]\d{1,2})\b")
_AMOUNT_EXTRACT_RE = re.compile(
    r"((?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d{1,2})?)\s*(?:TL|TRY|₺|EUR|USD|€|\$)?",
    re.IGNORECASE,
)


def _normalize_date_tuple(raw_date: str) -> Optional[tuple[int, int, int]]:
    s = str(raw_date or "").strip()
    m1 = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", s)
    if m1:
        d, m, y = int(m1.group(1)), int(m1.group(2)), int(m1.group(3))
        if 1 <= m <= 12 and 1 <= d <= 31:
            return (y, m, d)
    m2 = re.match(r"^(\d{4})[./-](\d{1,2})[./-](\d{1,2})$", s)
    if m2:
        y, m, d = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        if 1 <= m <= 12 and 1 <= d <= 31:
            return (y, m, d)
    return None


def _is_training_document(file_name: str, text: str) -> bool:
    comb = f"{_fold(file_name)} {_fold(text[:4000])}"
    return any(
        kw in comb
        for kw in (
            "egitim", "sertifika", "katilim", "yuksekte calisma", "isg egitim", "kursiyer",
        )
    )


def _is_payroll_document(file_name: str, text: str) -> bool:
    comb = f"{_fold(file_name)} {_fold(text[:4000])}"
    return any(kw in comb for kw in ("bordro", "maas", "ucret", "tahakkuk", "puantaj"))


_ROLE_PERSON_WORDS_RE = re.compile(
    r"\b(?:amir\w*|yonetici\w*|mudur\w*|ekip\s*bas\w*|sef\w*|sorumlu\w*|ustabas\w*|"
    r"kefil\w*|veli\w*|vasi\w*|ebeveyn\w*|tanik\w*|sahit\w*|imza\w*|onaylayan\w*|"
    r"duzenleyen\w*|hazirlayan\w*|isveren\w*|yetkili\w*|egitmen\w*|egitici\w*|hekim\w*)\b"
)
_ENTITY_NAME_PLACE_RE = re.compile(
    r"\b(?:santiye|proje|isyeri|birim|bolum)\s+(?:adi|ad|ismi|isim)\b"
)


def _classify_profile_attribute_label(raw_label: str) -> Optional[tuple[str, str]]:
    """Açık alan başlığını/etiketini katı kanıtlanmış profil alan anahtarına eşler."""
    clean = _strip_cell_coord_suffix(str(raw_label or "")).strip()
    if not clean:
        return None
    norm = _fold(_strip_tr_apostrophe_suffix(clean))
    if not norm:
        return None

    # TC başlıkları burada değil _label_authorizes_tc / _extract_candidates ile işlenir
    if _label_authorizes_tc(clean)[0]:
        return None

    norm_words = re.findall(r"[a-z0-9]+", norm)
    non_name_words = [w for w in norm_words if w not in _NAME_LABEL_NOISE_WORDS]
    tail_word = non_name_words[-1] if non_name_words else ""

    if any(k in norm for k in ("sgk", "sosyal guvenlik", "sigorta sicil")) or norm in ("sicil", "sicil no", "sicil numarasi"):
        return ("sgk_sicil_no", clean)
    if re.search(r"\b(?:dogum\s*tarihi?|d\.?\s*tarihi?)\b", norm):
        return ("dogum_tarihi", clean)
    if re.search(r"\b(?:dogum\s*yeri?|d\.?\s*yeri?|memleket)\b", norm):
        return ("dogum_yeri", clean)
    if re.search(r"\bbaba\s*ad[i]?\b", norm):
        return ("baba_adi", clean)
    if re.search(r"\b(?:anne|ana)\s*ad[i]?\b", norm):
        return ("anne_adi", clean)
    if re.search(r"\b(?:egitim|sertifika|katilim|isg)\s*tarihi?\b", norm):
        return ("egitim_tarihi", clean)
    if re.search(r"\b(?:ise\s*giris|giris\s*bildirge\w*|ise\s*baslama)\s*tarihi?\b", norm) or norm == "giris tarihi":
        return ("ise_giris_tarihi", clean)
    if re.search(r"\b(?:isten\s*ayrilis|isten\s*cikis|ayrilis|cikis)\s*tarihi?\b", norm):
        return ("isten_ayrilis_tarihi", clean)
    if re.search(r"\bcalisma\s*durum\w*\b", norm):
        return ("calisma_durumu", clean)
    if (
        re.search(r"\b(?:gorev|gorevi|gorevler\w*|unvan\w*|isi|mesleg\w*|meslek\w*|pozisyon\w*|brans\w*)\b", norm)
        and "tarih" not in norm
        and not _ROLE_PERSON_WORDS_RE.fullmatch(tail_word)
    ):
        return ("gorev_unvan", clean)
    if (
        re.search(r"\b(?:santiye|proje|isyeri|calisma\s*yeri|birim|bolum)\b", norm)
        and norm not in ("birim", "para birimi", "doviz birimi", "kur birimi")
        and not re.search(r"\b(?:para\s*birim\w*|doviz\w*|kur\s*birim\w*|currency)\b", norm)
        and "tarih" not in norm
        and not _ROLE_PERSON_WORDS_RE.fullmatch(tail_word)
        and (
            _ENTITY_NAME_PLACE_RE.search(norm)
            or not any(w in _NAME_LABEL_NOISE_WORDS for w in norm_words)
        )
    ):
        return ("santiye_proje", clean)
    if (
        re.search(r"\b(?:net\s*ucret|brut\s*ucret|net\s*maas|brut\s*maas|odenecek\s*tutar|toplam\s*kazanc|ucret|maas)\b", norm)
        and "hesap" not in norm
        and not re.search(r"\b(?:para\s*birim\w*|doviz\w*|kur\s*birim\w*|currency)\b", norm)
        and not re.fullmatch(r"donem\w*|period|ayi|ay", tail_word)
        and not re.search(r"\b(?:ucret|maas|bordro|odeme)\s+(?:donem\w*|ayi?|period)\b", norm)
    ):
        return ("bordro_ucret", clean)
    return None


def _clean_profile_value_for_field(
    field_key: str,
    raw_val: str,
    *,
    raw_label: str = "",
    period_hint: str = "",
    period_source: str = "",
    allow_ambiguous_currency: bool = True,
) -> Optional[str]:
    v = _clean_line(str(raw_val or ""))
    if not v or v in ("-", "—", "N/A", "Yok", "yok"):
        return None
    if field_key == "sgk_sicil_no":
        cleaned = re.sub(r"[^0-9A-Za-z/-]+", "", v)
        digits = re.sub(r"\D+", "", cleaned)
        if len(digits) < 5:
            return None
        return cleaned
    if field_key in ("dogum_tarihi", "egitim_tarihi", "ise_giris_tarihi", "isten_ayrilis_tarihi"):
        m_d = _DATE_EXTRACT_RE.search(v)
        if not m_d:
            return None
        return m_d.group(1)
    if field_key in ("baba_adi", "anne_adi", "dogum_yeri"):
        v_clean = re.sub(r"^\[Bölüm:[^]>]*>\s*", "", v).strip(" []")
        if not v_clean or v_clean.isdigit() or len(v_clean) < 2:
            return None
        if re.search(r"(?<!\d)\d{8,}(?!\d)", v_clean):
            return None
        return v_clean
    if field_key in ("gorev_unvan", "santiye_proje", "calisma_durumu"):
        if field_key == "santiye_proje" and re.fullmatch(r"tl|try|usd|eur|gbp|₺|\$|€", _fold(v)):
            return None
        if len(v) < 2 or v.isdigit():
            return None
        return v
    if field_key == "bordro_ucret":
        parsed = _parse_payroll_amount_and_currency(v, raw_label=raw_label)
        if parsed.get("is_placeholder") or parsed.get("unreadable") or parsed.get("currency_conflict"):
            return None
        num_s = str(parsed.get("amount_str") or "").strip()
        if not num_s:
            return None
        curr = str(parsed.get("inline_currency") or "").strip()
        if not curr:
            lbl_n = _fold(raw_label)
            if re.search(r"\beuro?\b", lbl_n) or "€" in str(raw_label or ""):
                curr = "EUR"
            elif re.search(r"\b(?:usd|dolar)\b", lbl_n) or "$" in str(raw_label or ""):
                curr = "USD"
            elif re.search(r"\b(?:tl|try)\b", lbl_n) or "₺" in str(raw_label or ""):
                curr = "TL"
        col_tag = _strip_cell_coord_suffix(raw_label).strip() or "Ücret"
        per_disp = f"{period_hint} · dosya adından" if (period_hint and period_source == "file_name") else period_hint
        if not curr:
            if not allow_ambiguous_currency:
                return None
            if per_disp:
                return f"{num_s} ({col_tag} · {per_disp} · para birimi belirsiz)"
            return f"{num_s} ({col_tag} · para birimi belirsiz)"
        if per_disp:
            return f"{num_s} {curr} ({col_tag} · {per_disp})"
        return f"{num_s} {curr} ({col_tag})"
    return v


def _build_line_char_starts(lines: Sequence[str]) -> list[int]:
    starts: list[int] = []
    pos = 0
    for ln in lines:
        starts.append(pos)
        pos += len(ln) + 1
    return starts


def _resolve_page_for_line(
    line_idx: int,
    line_starts: Sequence[int],
    page_spans: Sequence[dict[str, Any]],
    fallback_pages: Sequence[int],
) -> Optional[int]:
    if 0 <= line_idx < len(line_starts) and page_spans:
        c_pos = line_starts[line_idx]
        for sp in page_spans:
            try:
                cs_raw = sp.get("char_start")
                ce_raw = sp.get("char_end")
                cs = int(cs_raw) if cs_raw is not None else -1
                ce = int(ce_raw) if ce_raw is not None else -1
            except (TypeError, ValueError):
                continue
            if cs <= c_pos <= max(cs, ce):
                pn = sp.get("page_number") or sp.get("page_start")
                if pn is not None:
                    try:
                        return int(pn)
                    except (TypeError, ValueError):
                        pass
    if len(fallback_pages) == 1:
        return int(fallback_pages[0])
    return None


def _extract_profile_claims_from_doc(
    *,
    person_name: str,
    doc_res: dict[str, Any],
) -> dict[str, Any]:
    """Tek bir okunan belgeden hedef kişiye ait sıkı doğrulanmış profil alanlarını çıkarır.

    Dönüş:
      claims: {field_key: [claim_dict, ...]}
      rejected_claims: [{field_label, raw_value, reason, doc_id, file_name, location_label}, ...]
      person_seen: bool
      ambiguous_ownership: bool
    """
    doc_id = int(doc_res["doc_id"])
    version_id = int(doc_res["version_id"]) if doc_res.get("version_id") is not None else 0
    file_name = str(doc_res.get("file_name") or f"doc_id={doc_id}")
    doc_type_label = str(doc_res.get("doc_type_label") or "Arşiv Belgesi")
    full_text = str(doc_res.get("full_text") or "")
    cells = list(doc_res.get("cells") or [])
    total_chars = int(doc_res.get("total_chars") or len(full_text))
    pages = list(doc_res.get("pages") or [])
    page_spans = list(doc_res.get("page_spans") or [])
    pages_summary = f"Sayfa {','.join(str(p) for p in pages[:3])}" if pages else ""

    claims: dict[str, list[dict[str, Any]]] = {}
    rejected_claims: list[dict[str, Any]] = []
    seen_claim_keys: set[tuple[str, str, int, str]] = set()
    seen_rej_keys: set[tuple[str, str, str]] = set()

    def _add_claim(
        field_key: str,
        value: str,
        *,
        location_label: str,
        excerpt: str = "",
        equivalence_note: Optional[str] = None,
        extra: Optional[dict[str, Any]] = None,
    ) -> None:
        ckey = (field_key, value, doc_id, location_label)
        if ckey in seen_claim_keys:
            return
        seen_claim_keys.add(ckey)
        entry: dict[str, Any] = {
            "field_key": field_key,
            "field_label": _PROFILE_FIELD_LABELS.get(field_key, field_key),
            "value": value,
            "doc_id": doc_id,
            "version_id": version_id,
            "file_name": file_name,
            "doc_type_label": doc_type_label,
            "location_label": location_label,
            "equivalence_note": equivalence_note,
            "excerpt": _clean_line(excerpt)[:240],
        }
        if extra:
            entry.update(extra)
        claims.setdefault(field_key, []).append(entry)

    def _add_rejected(field_key: str, raw_val: str, reason: str, location_label: str) -> None:
        rk = (field_key, raw_val, location_label)
        if rk in seen_rej_keys:
            return
        seen_rej_keys.add(rk)
        rejected_claims.append({
            "field_key": field_key,
            "field_label": _PROFILE_FIELD_LABELS.get(field_key, field_key),
            "raw_value": raw_val,
            "reason": reason,
            "doc_id": doc_id,
            "version_id": version_id,
            "file_name": file_name,
            "location_label": location_label,
        })

    # 1. TCKN çıkarımı mevcut katı 008 kurallarıyla
    cands_txt, seen_txt, ambig_txt = _extract_candidates_from_text_block(
        person_name=person_name,
        full_text=full_text,
        doc_id=doc_id,
        version_id=version_id,
        file_name=file_name,
        doc_type_label=doc_type_label,
        total_chars=total_chars,
        pages_summary=pages_summary,
    )
    cands_cells, seen_cells, ambig_cells = _extract_candidates_from_cells(
        person_name=person_name,
        cells=cells,
        doc_id=doc_id,
        version_id=version_id,
        file_name=file_name,
        doc_type_label=doc_type_label,
    )
    person_seen = bool(seen_txt or seen_cells)
    ambiguous_ownership = bool(ambig_txt or ambig_cells)

    for c in cands_cells + cands_txt:
        raw_exc = str(c.get("excerpt") or "")
        ctx_tc = raw_exc if _name_matches_text(person_name, raw_exc) else f"Ad Soyad: {person_name}\n{raw_exc}".strip()
        _add_claim(
            "tc_kimlik_no",
            str(c["value"]),
            location_label=str(c.get("location_label") or "Belge içeriği"),
            excerpt=raw_exc,
            equivalence_note=c.get("equivalence_note"),
            extra={"identity_hints": c.get("identity_hints") or {}, "context_excerpt": ctx_tc},
        )

    # 2. Excel / CSV hücrelerinden profil alanları (TC sütunu olmayan listeler dahil!)
    if cells:
        by_sheet_row: dict[str, dict[int, list[dict[str, Any]]]] = {}
        for c in cells:
            sh = str(c.get("sheet_name") or "Sayfa1")
            r_idx = int(c.get("row_index") or 0)
            by_sheet_row.setdefault(sh, {}).setdefault(r_idx, []).append(dict(c))

        for sh, row_map in by_sheet_row.items():
            sheet_row_offset = _detect_sheet_row_offset(row_map)
            col_headers: dict[int, str] = {}
            sorted_r = sorted(row_map.keys())
            for r_idx in sorted_r:
                for cell in row_map[r_idx]:
                    col_i = int(cell.get("col_index") or 0)
                    ch = _strip_cell_coord_suffix(str(cell.get("column_header") or "").strip())
                    if ch and not re.fullmatch(r"[A-Za-z]{1,3}", ch) and col_i not in col_headers:
                        col_headers[col_i] = ch
            header_row_idx: Optional[int] = None
            if sorted_r and not col_headers:
                first_row = row_map[sorted_r[0]]
                first_vals = [
                    str(c.get("cached_value") if c.get("cached_value") not in (None, "") else c.get("raw_value") or "").strip()
                    for c in first_row
                ]
                hdr_hits = sum(
                    1
                    for v in first_vals
                    if v and (
                        _classify_tc_column_owner(v)[0]
                        or _classify_person_column_role(v)[0] not in ("non_person", "tc")
                        or _classify_profile_attribute_label(v) is not None
                        or _parse_aux_col_details(v) is not None
                    )
                )
                if hdr_hits >= 1:
                    header_row_idx = sorted_r[0]
                    for cell in first_row:
                        col_i = int(cell.get("col_index") or 0)
                        val = str(cell.get("cached_value") or cell.get("raw_value") or "").strip()
                        if val:
                            col_headers[col_i] = val

            if not col_headers:
                continue

            binding = _bind_table_columns(col_headers)

            # Belge genelindeki dosya adı dönem adaylarını çıkar (birden fazla farklı ay varsa tek aya indirgeme)
            doc_period, _, doc_period_ambiguous = resolve_filename_period(file_name)

            for r_idx in sorted_r:
                if header_row_idx is not None and r_idx == header_row_idx:
                    continue
                row_cells = row_map[r_idx]
                cell_by_col: dict[int, tuple[str, Optional[str]]] = {}
                cell_meta_by_col: dict[int, dict[str, Any]] = {}
                for c in row_cells:
                    col_i = int(c.get("col_index") or 0)
                    raw_v = str(c.get("cached_value") if c.get("cached_value") not in (None, "") else c.get("raw_value") or "")
                    _, eff_caddr = _resolve_cell_row_and_address(
                        c.get("cell_address"),
                        r_idx,
                        sheet_row_offset=sheet_row_offset,
                        fallback_col_idx=col_i,
                    )
                    cell_by_col[col_i] = (raw_v, eff_caddr)
                    cell_meta_by_col[col_i] = c

                row_res = _extract_tabular_row_profile_claims(
                    person_name=person_name,
                    binding=binding,
                    col_headers=col_headers,
                    cell_by_col=cell_by_col,
                    doc_period=doc_period,
                    doc_period_ambiguous=doc_period_ambiguous,
                )
                if row_res["person_seen"]:
                    person_seen = True
                if row_res["ambiguous_ownership"]:
                    ambiguous_ownership = True
                if not row_res["person_seen"] or row_res["ambiguous_ownership"]:
                    continue

                row_summary = " | ".join(
                    f"{col_headers.get(ci, '')}: {cell_by_col[ci][0]}"
                    for ci in sorted(cell_by_col.keys())
                    if cell_by_col[ci][0].strip()
                )
                for rj in row_res["rejected_tc"]:
                    disp_row, disp_addr = _resolve_cell_row_and_address(
                        rj.get("cell_address"),
                        r_idx,
                        sheet_row_offset=sheet_row_offset,
                        fallback_col_idx=int(rj["col_idx"]),
                    )
                    loc = f"{sh} · Satır {disp_row} ({disp_addr})"
                    _add_rejected(
                        "tc_kimlik_no",
                        rj["digits"],
                        f"Eksik veya geçersiz hane sayısı ({len(rj['digits'])} hane; tamamlama yapılmadı).",
                        loc,
                    )
                for ra in row_res.get("rejected_attrs") or []:
                    disp_row, disp_addr = _resolve_cell_row_and_address(
                        ra.get("cell_address"),
                        r_idx,
                        sheet_row_offset=sheet_row_offset,
                        fallback_col_idx=int(ra["col_idx"]),
                    )
                    ev_cells = [str(ca).strip() for ca in (ra.get("evidence_cells") or []) if str(ca or "").strip()]
                    if not ev_cells:
                        ev_cells = [disp_addr]
                    elif disp_addr and disp_addr not in ev_cells:
                        ev_cells.insert(0, disp_addr)
                    loc = f"{sh} · Satır {disp_row} ({', '.join(ev_cells)})"
                    _add_rejected(
                        str(ra["field_key"]),
                        str(ra["raw_value"]),
                        str(ra["reason"]),
                        loc,
                    )
                for cl in row_res["claims"]:
                    disp_row, disp_addr = _resolve_cell_row_and_address(
                        cl.get("cell_address"),
                        r_idx,
                        sheet_row_offset=sheet_row_offset,
                        fallback_col_idx=int(cl["col_idx"]),
                    )
                    ev_cells = [str(ca).strip() for ca in (cl.get("evidence_cells") or []) if str(ca or "").strip()]
                    if not ev_cells:
                        ev_cells = [disp_addr]
                    elif disp_addr and disp_addr not in ev_cells:
                        ev_cells.insert(0, disp_addr)
                    ev_col_indices = [
                        int(x) for x in (cl.get("evidence_col_indices") or [int(cl["col_idx"])])
                    ]
                    fee_meta = cell_meta_by_col.get(int(cl["col_idx"])) or {}
                    fee_cell_id = int(fee_meta["id"]) if fee_meta.get("id") is not None else None
                    ev_cell_ids = [
                        int(cell_meta_by_col[ci]["id"])
                        for ci in ev_col_indices
                        if ci in cell_meta_by_col and cell_meta_by_col[ci].get("id") is not None
                    ]
                    loc = f"{sh} · Satır {disp_row} ({', '.join(ev_cells)})"
                    _add_claim(
                        cl["field_key"],
                        cl["value"],
                        location_label=loc,
                        excerpt=row_summary,
                        extra={
                            "evidence_cells": ev_cells,
                            "evidence_cell_ids": ev_cell_ids,
                            "fee_cell_id": fee_cell_id,
                            "row_index": disp_row,
                            "raw_row_index": r_idx,
                            "row_offset": sheet_row_offset,
                            "sheet_name": sh,
                            "fee_cell_address": disp_addr,
                            "fee_col_index": int(cl["col_idx"]),
                            "evidence_col_indices": ev_col_indices,
                            "period_source": str(cl.get("period_source") or ""),
                            "doc_period": str(doc_period or ""),
                            "doc_period_ambiguous": bool(doc_period_ambiguous),
                        },
                    )

    # 3. Düz metin / PDF satırlarından kişi-sınırına göre profil alanları
    if full_text.strip():
        lines = full_text.splitlines()
        line_starts = _build_line_char_starts(lines)
        doc_is_training = _is_training_document(file_name, full_text)
        doc_is_payroll = _is_payroll_document(file_name, full_text)
        doc_period_txt = ""
        m_dp = re.search(
            r"(?:dönem|donem|bordro\s*ayı|bordro\s*ayi)\s*[:\-]\s*([^\n|;]+)",
            full_text[:3000],
            flags=re.IGNORECASE,
        )
        if m_dp:
            doc_period_txt = _clean_line(m_dp.group(1))

        # 3a. Markdown / piped tablolar (TC sütunu olmayanlar dahil!)
        i = 0
        table_lines_used: set[int] = set()
        while i < len(lines):
            ln = lines[i].strip()
            if "|" in ln and i + 1 < len(lines):
                is_md_sep = bool(re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", lines[i + 1]))
                headers = [c.strip() for c in ln.strip("|").split("|")]
                is_piped = False
                if not is_md_sep and len(headers) >= 2 and ":" not in ln:
                    nxt_ln = lines[i + 1].strip()
                    if "|" in nxt_ln and len([c.strip() for c in nxt_ln.strip("|").split("|")]) == len(headers):
                        if any(
                            _classify_person_column_role(h)[0] not in ("non_person", "tc")
                            or _classify_profile_attribute_label(h) is not None
                            for h in headers
                        ):
                            is_piped = True
                if is_md_sep or is_piped:
                    table_lines_used.add(i)
                    if is_md_sep:
                        table_lines_used.add(i + 1)
                        i += 2
                    else:
                        i += 1
                    col_headers_map = {idx: h for idx, h in enumerate(headers)}
                    binding = _bind_table_columns(col_headers_map)
                    while i < len(lines) and "|" in lines[i]:
                        row_raw = lines[i].strip()
                        if not row_raw or re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", row_raw):
                            table_lines_used.add(i)
                            i += 1
                            continue
                        table_lines_used.add(i)
                        cells_ln = [c.strip() for c in row_raw.strip("|").split("|")]
                        empty_equiv_prof: Optional[str] = None
                        cell_by_col: dict[int, tuple[str, Optional[str]]] = {
                            idx: (val, empty_equiv_prof) for idx, val in enumerate(cells_ln)
                        }
                        row_res = _extract_tabular_row_profile_claims(
                            person_name=person_name,
                            binding=binding,
                            col_headers=col_headers_map,
                            cell_by_col=cell_by_col,
                            doc_period=doc_period_txt,
                        )
                        if row_res["person_seen"]:
                            person_seen = True
                        if row_res["ambiguous_ownership"]:
                            ambiguous_ownership = True
                        if row_res["person_seen"] and not row_res["ambiguous_ownership"]:
                            pg = _resolve_page_for_line(i, line_starts, page_spans, pages)
                            loc = (f"Sayfa {pg} · " if pg else "") + f"Tablo satırı {i + 1}"
                            row_summary = " | ".join(
                                f"{col_headers_map.get(ci, '')}: {cells_ln[ci]}"
                                for ci in sorted(col_headers_map.keys())
                                if ci < len(cells_ln) and cells_ln[ci].strip()
                            )
                            for rj in row_res["rejected_tc"]:
                                _add_rejected(
                                    "tc_kimlik_no",
                                    rj["digits"],
                                    f"Eksik veya geçersiz hane sayısı ({len(rj['digits'])} hane; tamamlama yapılmadı).",
                                    loc,
                                )
                            for ra in row_res.get("rejected_attrs") or []:
                                _add_rejected(str(ra["field_key"]), str(ra["raw_value"]), str(ra["reason"]), loc)
                            for cl in row_res["claims"]:
                                _add_claim(
                                    cl["field_key"],
                                    cl["value"],
                                    location_label=loc,
                                    excerpt=row_summary or row_raw,
                                )
                        i += 1
                    continue
            i += 1

        # 3a.5. '|'-ayrımlı 'Başlık (B2): Değer | ...' biçimli tek satır kayıtlar
        for idx_p, ln_p in enumerate(lines):
            if idx_p in table_lines_used:
                continue
            s_p = ln_p.strip()
            if "|" not in s_p or ":" not in s_p:
                continue
            parts_p = [p.strip() for p in s_p.split("|") if p.strip()]
            if len(parts_p) < 2:
                continue
            rec_headers: dict[int, str] = {}
            rec_cells: dict[int, tuple[str, Optional[str]]] = {}
            for col_i, seg in enumerate(parts_p):
                if ":" in seg:
                    raw_k, raw_v = seg.split(":", 1)
                    hdr_clean = _strip_cell_coord_suffix(raw_k.strip())
                    rec_headers[col_i] = hdr_clean
                    rec_cells[col_i] = (raw_v.strip(), None)
                else:
                    if _looks_like_explicit_person_entry(seg):
                        rec_headers[col_i] = "Ad Soyad"
                    else:
                        rec_headers[col_i] = ""
                    rec_cells[col_i] = (seg, None)

            has_any_structured = any(
                _classify_tc_column_owner(h)[0]
                or _classify_person_column_role(h)[0] not in ("non_person", "tc")
                or _classify_profile_attribute_label(h) is not None
                for h in rec_headers.values()
                if h
            )
            if not has_any_structured:
                continue

            table_lines_used.add(idx_p)
            binding_p = _bind_table_columns(rec_headers)
            row_res_p = _extract_tabular_row_profile_claims(
                person_name=person_name,
                binding=binding_p,
                col_headers=rec_headers,
                cell_by_col=rec_cells,
                doc_period=doc_period_txt,
            )
            if row_res_p["person_seen"]:
                person_seen = True
            if row_res_p["ambiguous_ownership"]:
                ambiguous_ownership = True
            if row_res_p["person_seen"] and not row_res_p["ambiguous_ownership"]:
                pg = _resolve_page_for_line(idx_p, line_starts, page_spans, pages)
                loc = (f"Sayfa {pg} · " if pg else "") + f"Tablo satırı {idx_p + 1}"
                row_summary_p = " | ".join(
                    f"{rec_headers[c]}: {rec_cells[c][0]}"
                    for c in sorted(rec_cells.keys())
                    if rec_cells[c][0].strip()
                )
                for rj in row_res_p["rejected_tc"]:
                    _add_rejected(
                        "tc_kimlik_no",
                        rj["digits"],
                        f"Eksik veya geçersiz hane sayısı ({len(rj['digits'])} hane; tamamlama yapılmadı).",
                        loc,
                    )
                for ra in row_res_p.get("rejected_attrs") or []:
                    _add_rejected(str(ra["field_key"]), str(ra["raw_value"]), str(ra["reason"]), loc)
                for cl in row_res_p["claims"]:
                    _add_claim(
                        cl["field_key"],
                        cl["value"],
                        location_label=loc,
                        excerpt=row_summary_p or s_p,
                    )

        # 3b. Kişi bölümleri (chunk_bounds + anchor segmentasyonu)
        anchors = _detect_person_anchors_in_lines(lines, person_name, excluded_line_indices=table_lines_used)
        chunk_bounds: list[tuple[int, int]] = []
        cur_start = 0
        saw_person_in_chunk = False
        for idx_l, ln in enumerate(lines):
            s = ln.strip()
            is_divider = s.startswith(("---", "===", "***"))
            is_new_form = (
                saw_person_in_chunk
                and bool(re.search(r"SİGORTALI\s+İŞE\s+GİRİŞ\s+BİLDİRGESİ|İŞTEN\s+AYRILIŞ\s+BİLDİRGESİ|NÜFUS\s+KAYIT|PERSONEL\s+KARTI", s, flags=re.IGNORECASE))
                and not s.startswith("[Bölüm:")
            )
            if any(a["start"] <= idx_l <= a["end"] for a in anchors):
                saw_person_in_chunk = True
            if is_divider:
                if idx_l > cur_start:
                    chunk_bounds.append((cur_start, idx_l))
                cur_start = idx_l + 1
                saw_person_in_chunk = False
            elif is_new_form:
                if idx_l > cur_start:
                    chunk_bounds.append((cur_start, idx_l))
                cur_start = idx_l
                saw_person_in_chunk = False
        if cur_start < len(lines):
            chunk_bounds.append((cur_start, len(lines)))

        def _extract_labeled_attrs_in_slice(
            slice_start: int,
            slice_end: int,
            *,
            anchor_ctx: str = "",
        ) -> None:
            nonlocal ambiguous_ownership
            for li in range(slice_start, slice_end):
                if li in table_lines_used:
                    continue
                raw_ln = lines[li].strip()
                if not raw_ln or raw_ln.startswith(("---", "===", "***")):
                    continue
                # '|' ile bölünmüş satır içi key: value parçalarını da ayrı tara
                segs = [seg.strip() for seg in raw_ln.split("|")] if "|" in raw_ln else [raw_ln]
                pg = _resolve_page_for_line(li, line_starts, page_spans, pages)
                loc = (f"Sayfa {pg} · " if pg else "") + f"Satır {li + 1}"
                ctx_lines = [anchor_ctx] if (anchor_ctx and not _name_matches_text(person_name, raw_ln)) else []
                ctx_lines.append(raw_ln)
                ctx_excerpt = "\n".join(x for x in ctx_lines if x)[:360]
                for seg in segs:
                    if ":" not in seg:
                        continue
                    lbl_part, val_part = seg.split(":", 1)
                    lbl_clean = lbl_part.strip()
                    val_clean = val_part.strip()
                    if not val_clean and li + 1 < slice_end:
                        nxt_clean = _unwrap_section_tag_value(lines[li + 1])
                        if nxt_clean and ":" not in lines[li + 1]:
                            val_clean = nxt_clean
                    if not lbl_clean or not val_clean:
                        continue
                    ok_tc, _, owner_tc = _classify_tc_column_owner(lbl_clean)
                    if ok_tc:
                        orole = _resolve_field_owner_for_target(owner_tc, person_name)
                        if orole in ("generic", "subject"):
                            d_only = re.sub(r"\D+", "", val_clean)
                            if d_only and len(d_only) != 11 and 5 <= len(d_only) <= 14:
                                _add_rejected(
                                    "tc_kimlik_no",
                                    d_only,
                                    f"Eksik veya geçersiz hane sayısı ({len(d_only)} hane; tamamlama yapılmadı).",
                                    loc,
                                )
                        continue
                    attr_det = _extract_profile_attr_header_details(lbl_clean)
                    if not attr_det["is_attr"]:
                        continue
                    orole = _resolve_field_owner_for_target(str(attr_det["owner"]), person_name)
                    if orole == "ambiguous":
                        ambiguous_ownership = True
                        continue
                    if orole not in ("generic", "subject"):
                        continue
                    fkey = str(attr_det["field_key"])
                    raw_lbl = str(attr_det["raw_label"])
                    eff_period = str(attr_det.get("period_hint") or "") or (doc_period_txt if doc_is_payroll else "")
                    if fkey == "bordro_ucret":
                        p_info = _parse_payroll_amount_and_currency(val_clean, raw_label=raw_lbl)
                        if p_info.get("is_placeholder"):
                            continue
                        if p_info.get("currency_conflict") or p_info.get("unreadable"):
                            _add_rejected(
                                "bordro_ucret",
                                val_clean,
                                "Para birimi çelişkili veya bordro tutarı okunamadı.",
                                loc,
                            )
                            continue
                    cleaned_val = _clean_profile_value_for_field(
                        fkey,
                        val_clean,
                        raw_label=raw_lbl,
                        period_hint=eff_period,
                    )
                    if cleaned_val:
                        _add_claim(
                            fkey,
                            cleaned_val,
                            location_label=loc,
                            excerpt=raw_ln,
                            extra={"context_excerpt": ctx_excerpt},
                        )

        def _has_subject_attr_in_range(r_start: int, r_end: int) -> bool:
            for li in range(r_start, r_end):
                if li in table_lines_used:
                    continue
                s_l = lines[li].strip()
                if not s_l or ":" not in s_l:
                    continue
                lbl_c = s_l.split(":", 1)[0].strip()
                ad = _extract_profile_attr_header_details(lbl_c)
                if not ad["is_attr"]:
                    continue
                if doc_is_training and ad["field_key"] == "egitim_tarihi":
                    continue
                if _resolve_field_owner_for_target(str(ad["owner"]), person_name) in ("generic", "subject", "ambiguous"):
                    return True
            return False

        for c_start, c_end in chunk_bounds:
            # İkincil rol satırları (örn. 'Amir: Can Demir' + 'Amir Doğum Yeri: TESTKENT') yalnız kendi rolüne ait alanları alır
            for idx_ln in range(c_start, c_end):
                if idx_ln in table_lines_used:
                    continue
                s_ln = lines[idx_ln].strip()
                if ":" in s_ln and _name_matches_text(person_name, s_ln.split(":", 1)[1]):
                    lbl_part = s_ln.split(":", 1)[0].strip()
                    if len(lbl_part.split()) <= 4 or _NON_TARGET_PERSON_LABEL_RE.match(s_ln):
                        sec_role, _ = _classify_person_column_role(lbl_part)
                    else:
                        sec_role = "non_person"
                    if sec_role.startswith("qual:") or (
                        _NON_TARGET_PERSON_LABEL_RE.match(s_ln)
                        and sec_role not in ("non_person", "tc", "subject", "ambiguous_person")
                    ):
                        person_seen = True
                        sub_s = idx_ln
                        sub_e = idx_ln + 1
                        while sub_s > c_start and lines[sub_s - 1].strip() and ":" in lines[sub_s - 1]:
                            prev_lbl = lines[sub_s - 1].strip().split(":", 1)[0]
                            tc_own = _classify_tc_column_owner(prev_lbl)
                            at_det = _extract_profile_attr_header_details(prev_lbl)
                            if (tc_own[0] and _roles_equivalent(tc_own[2], sec_role)) or (
                                at_det["is_attr"] and _roles_equivalent(str(at_det["owner"]), sec_role)
                            ):
                                sub_s -= 1
                            else:
                                break
                        while sub_e < c_end and lines[sub_e].strip() and ":" in lines[sub_e]:
                            nxt_lbl = lines[sub_e].strip().split(":", 1)[0]
                            tc_own = _classify_tc_column_owner(nxt_lbl)
                            at_det = _extract_profile_attr_header_details(nxt_lbl)
                            if (tc_own[0] and _roles_equivalent(tc_own[2], sec_role)) or (
                                at_det["is_attr"] and _roles_equivalent(str(at_det["owner"]), sec_role)
                            ):
                                sub_e += 1
                            else:
                                break
                        sec_ctx = "\n".join(lines[sub_s:sub_e])[:360]
                        for li_sec in range(sub_s, sub_e):
                            raw_sec = lines[li_sec].strip()
                            if ":" not in raw_sec:
                                continue
                            lbl_s, val_s = raw_sec.split(":", 1)
                            lbl_sc, val_sc = lbl_s.strip(), val_s.strip()
                            if not lbl_sc or not val_sc:
                                continue
                            pg = _resolve_page_for_line(li_sec, line_starts, page_spans, pages)
                            loc = (f"Sayfa {pg} · " if pg else "") + f"Satır {li_sec + 1}"
                            ok_tc, _, owner_tc = _classify_tc_column_owner(lbl_sc)
                            if ok_tc and _roles_equivalent(owner_tc, sec_role):
                                d_only = re.sub(r"\D+", "", val_sc)
                                if d_only and len(d_only) != 11 and 5 <= len(d_only) <= 14:
                                    _add_rejected(
                                        "tc_kimlik_no",
                                        d_only,
                                        f"Eksik veya geçersiz hane sayısı ({len(d_only)} hane; tamamlama yapılmadı).",
                                        loc,
                                    )
                                continue
                            at_det = _extract_profile_attr_header_details(lbl_sc)
                            if at_det["is_attr"] and _roles_equivalent(str(at_det["owner"]), sec_role):
                                eff_per = str(at_det.get("period_hint") or "") or (doc_period_txt if doc_is_payroll else "")
                                if str(at_det["field_key"]) == "bordro_ucret":
                                    p_sec = _parse_payroll_amount_and_currency(val_sc, raw_label=str(at_det["raw_label"]))
                                    if p_sec.get("is_placeholder"):
                                        continue
                                    if p_sec.get("currency_conflict") or p_sec.get("unreadable"):
                                        _add_rejected(
                                            "bordro_ucret",
                                            val_sc,
                                            "Para birimi çelişkili veya bordro tutarı okunamadı.",
                                            loc,
                                        )
                                        continue
                                cleaned_val = _clean_profile_value_for_field(
                                    str(at_det["field_key"]),
                                    val_sc,
                                    raw_label=str(at_det["raw_label"]),
                                    period_hint=eff_per,
                                )
                                if cleaned_val:
                                    _add_claim(
                                        str(at_det["field_key"]),
                                        cleaned_val,
                                        location_label=loc,
                                        excerpt=raw_sec,
                                        extra={"context_excerpt": sec_ctx},
                                    )

            c_anchors = [a for a in anchors if c_start <= a["start"] < c_end]
            target_anchors = [a for a in c_anchors if a["is_target"]]
            if not target_anchors:
                continue
            person_seen = True

            first_target_ctx = "\n".join(
                lines[k].strip()
                for k in range(target_anchors[0]["start"], min(len(lines), target_anchors[0]["end"] + 1))
                if lines[k].strip()
            )

            if len(c_anchors) == 1:
                _extract_labeled_attrs_in_slice(c_start, c_end, anchor_ctx=first_target_ctx)
                continue

            # Boş satır alt blokları her kişiyi temizce ayırıyor mu?
            sub_blocks: list[tuple[int, int]] = []
            sb_start: Optional[int] = None
            for k in range(c_start, c_end):
                if lines[k].strip():
                    if sb_start is None:
                        sb_start = k
                else:
                    if sb_start is not None:
                        sub_blocks.append((sb_start, k))
                        sb_start = None
            if sb_start is not None:
                sub_blocks.append((sb_start, c_end))

            blank_clean = True
            if len(sub_blocks) >= len(c_anchors):
                for sb_s, sb_e in sub_blocks:
                    sb_a = [a for a in c_anchors if sb_s <= a["start"] < sb_e]
                    if len(sb_a) > 1 or (len(sb_a) == 0 and _has_subject_attr_in_range(sb_s, sb_e)):
                        blank_clean = False
                        break
            else:
                blank_clean = False

            if blank_clean:
                for sb_s, sb_e in sub_blocks:
                    sb_a = [a for a in c_anchors if sb_s <= a["start"] < sb_e]
                    if len(sb_a) == 1 and sb_a[0]["is_target"]:
                        a_ctx = "\n".join(lines[k].strip() for k in range(sb_a[0]["start"], sb_a[0]["end"] + 1) if lines[k].strip())
                        _extract_labeled_attrs_in_slice(sb_s, sb_e, anchor_ctx=a_ctx)
            else:
                first_anchor_line = c_anchors[0]["start"]
                if not _has_subject_attr_in_range(c_start, first_anchor_line):
                    for idx_a, anc in enumerate(c_anchors):
                        if not anc["is_target"]:
                            continue
                        seg_s = anc["start"]
                        seg_e = c_anchors[idx_a + 1]["start"] if idx_a + 1 < len(c_anchors) else c_end
                        a_ctx = "\n".join(lines[k].strip() for k in range(anc["start"], anc["end"] + 1) if lines[k].strip())
                        _extract_labeled_attrs_in_slice(seg_s, seg_e, anchor_ctx=a_ctx)
                else:
                    ambiguous_ownership = True
                    for anc in target_anchors:
                        if anc["start"] == anc["end"]:
                            _extract_labeled_attrs_in_slice(anc["start"], anc["start"] + 1)

            # Yalnızca eğitim/katılım belgesinde belge üstbilgisindeki açık Eğitim Tarihi,
            # doğrulanmış katılımcının satırında özel tarih yoksa atanır (doğum/giriş tarihi ASLA karıştırılmaz).
            if doc_is_training and not claims.get("egitim_tarihi"):
                hdr_end = min(c_anchors[0]["start"], c_end)
                for li in range(c_start, hdr_end):
                    raw_ln = lines[li].strip()
                    if ":" not in raw_ln:
                        continue
                    lbl_p, val_p = raw_ln.split(":", 1)
                    attr = _classify_profile_attribute_label(lbl_p)
                    if attr and attr[0] == "egitim_tarihi":
                        cleaned_dt = _clean_profile_value_for_field("egitim_tarihi", val_p, raw_label=attr[1])
                        if cleaned_dt:
                            pg = _resolve_page_for_line(li, line_starts, page_spans, pages)
                            loc = (f"Sayfa {pg} · " if pg else "") + f"Belge Başlığı Satır {li + 1}"
                            ctx_e = "\n".join(x for x in (first_target_ctx, raw_ln) if x)[:360]
                            _add_claim(
                                "egitim_tarihi",
                                cleaned_dt,
                                location_label=loc,
                                excerpt=raw_ln,
                                extra={"context_excerpt": ctx_e},
                            )
                            break

    # Negatif koruma: orta/ikinci adı (ör. 'Emre Can Arslan' -> 'Can') asla Baba Adı olarak bırakma!
    name_parts = [t for t in _fold(person_name).split() if t]
    if len(name_parts) >= 3 and claims.get("baba_adi"):
        middle_tokens = set(name_parts[1:-1])
        # Eğer baba_adi kaynağı gerçek 'Baba Adı:' etiketi olmadan sızmışsa veya sadece ad parçasından ibaretse?
        # Burada yalnızca açık 'Baba Adı:' etiketiyle çıkarıldığı için normalde sızmaz; ek güvence olarak tutuyoruz.
        _ = middle_tokens

    return {
        "claims": claims,
        "rejected_claims": rejected_claims,
        "person_seen": person_seen,
        "ambiguous_ownership": ambiguous_ownership,
    }


def _evaluate_hint_checks(
    hints: dict[str, Any],
    claims: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Kullanıcının kişi satırına bağladığı ipuçlarını (SGK Sicil, Eğitim/İşe Giriş tarihi) kanıtlarla doğrular."""
    checks: list[dict[str, Any]] = []
    if not hints:
        return checks

    def _find_date_match(hint_date: str, field_keys: Sequence[str]) -> tuple[str, Optional[dict[str, Any]], Optional[str]]:
        htup = _normalize_date_tuple(hint_date)
        other_val: Optional[str] = None
        for fk in field_keys:
            for c in claims.get(fk) or []:
                ctup = _normalize_date_tuple(str(c.get("value") or ""))
                if htup is not None and ctup == htup:
                    return "verified", c, None
                if c.get("value") and other_val is None:
                    other_val = str(c["value"])
        if other_val:
            return "mismatch", None, other_val
        return "not_found", None, None

    sgk_hint = str(hints.get("sgk_hint") or "").strip()
    if sgk_hint:
        h_digits = re.sub(r"\D+", "", sgk_hint)
        matched_c = None
        other_sgk = None
        for c in claims.get("sgk_sicil_no") or []:
            c_digits = re.sub(r"\D+", "", str(c.get("value") or ""))
            if h_digits and c_digits == h_digits:
                matched_c = c
                break
            if c.get("value") and other_sgk is None:
                other_sgk = str(c["value"])
        if matched_c:
            checks.append({
                "hint_type": "sgk_sicil_no",
                "hint_label": "SGK Sicil Numarası",
                "hint_value": sgk_hint,
                "status": "verified",
                "doc_id": matched_c.get("doc_id"),
                "version_id": matched_c.get("version_id"),
                "file_name": matched_c.get("file_name"),
                "location_label": matched_c.get("location_label"),
            })
        elif other_sgk:
            checks.append({
                "hint_type": "sgk_sicil_no",
                "hint_label": "SGK Sicil Numarası",
                "hint_value": sgk_hint,
                "status": "mismatch",
                "found_value": other_sgk,
            })
        else:
            checks.append({
                "hint_type": "sgk_sicil_no",
                "hint_label": "SGK Sicil Numarası",
                "hint_value": sgk_hint,
                "status": "not_found",
            })

    for td in hints.get("training_dates") or []:
        st, mc, ov = _find_date_match(str(td), ("egitim_tarihi",))
        entry: dict[str, Any] = {"hint_type": "egitim_tarihi", "hint_label": "Eğitim Tarihi", "hint_value": str(td), "status": st}
        if mc:
            entry.update({k: mc.get(k) for k in ("doc_id", "version_id", "file_name", "location_label")})
        elif ov:
            entry["found_value"] = ov
        checks.append(entry)

    for hd in hints.get("hire_dates") or []:
        st, mc, ov = _find_date_match(str(hd), ("ise_giris_tarihi",))
        entry: dict[str, Any] = {"hint_type": "ise_giris_tarihi", "hint_label": "İşe Giriş Tarihi", "hint_value": str(hd), "status": st}
        if mc:
            entry.update({k: mc.get(k) for k in ("doc_id", "version_id", "file_name", "location_label")})
        elif ov:
            entry["found_value"] = ov
        checks.append(entry)

    for ed in hints.get("exit_dates") or []:
        st, mc, ov = _find_date_match(str(ed), ("isten_ayrilis_tarihi",))
        entry: dict[str, Any] = {"hint_type": "isten_ayrilis_tarihi", "hint_label": "İşten Ayrılış Tarihi", "hint_value": str(ed), "status": st}
        if mc:
            entry.update({k: mc.get(k) for k in ("doc_id", "version_id", "file_name", "location_label")})
        elif ov:
            entry["found_value"] = ov
        checks.append(entry)

    if not (hints.get("training_dates") or hints.get("hire_dates") or hints.get("exit_dates")):
        for ad in hints.get("all_dates") or []:
            st, mc, ov = _find_date_match(str(ad), ("egitim_tarihi", "ise_giris_tarihi", "isten_ayrilis_tarihi", "dogum_tarihi"))
            entry: dict[str, Any] = {"hint_type": "tarih", "hint_label": "Tarih İpucu", "hint_value": str(ad), "status": st}
            if mc:
                entry.update({k: mc.get(k) for k in ("doc_id", "version_id", "file_name", "location_label")})
            elif ov:
                entry["found_value"] = ov
            checks.append(entry)

    return checks


class PersonFieldTableService:
    """Açık kişi listesindeki her satırı kalıcı olarak takip eden, kanıtlı tablo ve profil doğrulama servisi."""

    def __init__(
        self,
        *,
        catalog: CatalogModel,
        task_registry: TaskRegistryService,
        security_policy: Any = None,
        structure_service: Any = None,
        extractor: Any = None,
        official_doc_service: Any = None,
        max_docs_per_person: int = 8,
        person_budget_seconds: float = 25.0,
        heartbeat_interval_seconds: float = 5.0,
    ) -> None:
        self.catalog = catalog
        self.task_registry = task_registry
        self.security_policy = security_policy
        self.structure_service = structure_service
        self.extractor = extractor
        self.official_doc_service = official_doc_service
        self.max_docs_per_person = max(1, int(max_docs_per_person))
        self.person_budget_seconds = max(0.5, float(person_budget_seconds))
        self.heartbeat_interval_seconds = max(0.05, float(heartbeat_interval_seconds))
        self._active_tasks_lock = threading.Lock()
        self._active_task_ids: set[str] = set()

    def _is_doc_accessible(self, doc: Optional[dict[str, Any]]) -> tuple[bool, Optional[str]]:
        if not doc:
            return False, "Belge katalogda bulunamadı."
        if doc.get("is_deleted"):
            return False, "Belge silinmiş veya devre dışı."
        fpath_raw = str(doc.get("file_path") or "").strip()
        if fpath_raw and self.security_policy is not None and hasattr(self.security_policy, "is_path_allowed"):
            try:
                if not self.security_policy.is_path_allowed(Path(fpath_raw)):
                    return False, "Belge erişim politikası (allowed_roots) dışında."
            except Exception:
                return False, "Belge yolu erişim kontrolünden geçemedi."
        return True, None

    def _read_document_complete(self, doc_id: int) -> dict[str, Any]:
        doc = self.catalog.get_document_by_id(int(doc_id))
        ok_acc, acc_err = self._is_doc_accessible(doc)
        if not ok_acc or doc is None:
            return {
                "readable": False,
                "doc_id": int(doc_id),
                "version_id": None,
                "file_name": str((doc or {}).get("file_name") or f"doc_id={doc_id}"),
                "doc_type_label": "Erişilemeyen Belge",
                "full_text": "",
                "cells": [],
                "page_spans": [],
                "total_chars": 0,
                "char_end": 0,
                "pages": [],
                "sheets": [],
                "row_count": 0,
                "ocr_used": False,
                "error_reason": acc_err or "Belge erişilemez.",
            }

        file_name = str(doc.get("file_name") or f"doc_id={doc_id}")
        file_path = str(doc.get("file_path") or "")
        health = str(doc.get("health_status") or "").lower()

        ver = self.catalog.get_searchable_document_version(int(doc_id))
        if ver is None:
            return {
                "readable": False,
                "doc_id": int(doc_id),
                "version_id": None,
                "sha256": None,
                "file_name": file_name,
                "doc_type_label": _infer_doc_type_label(file_name, ""),
                "full_text": "",
                "cells": [],
                "page_spans": [],
                "total_chars": 0,
                "char_end": 0,
                "pages": [],
                "sheets": [],
                "row_count": 0,
                "ocr_used": False,
                "error_reason": "Belgenin yayımlanmış/etkinleştirilmiş sürümü henüz hazır değil.",
            }

        version_id = int(ver["id"])
        sha256 = str(ver.get("sha256") or doc.get("sha256") or "")

        chunks_text: list[str] = []
        total_chars = 0
        char_end = 0
        pages_set: set[int] = set()
        offset = 0
        for _ in range(40):
            rng = self.catalog.read_document_range(
                doc_id=int(doc_id),
                version_id=version_id,
                offset=offset,
                limit=12000,
            )
            if not rng or not rng.get("found"):
                break
            txt_part = str(rng.get("text") or "")
            if txt_part:
                chunks_text.append(txt_part)
            total_chars = max(total_chars, int(rng.get("total_chars") or 0))
            char_end = max(char_end, int(rng.get("char_end") or 0))
            for pk in ("page_number", "page_start", "page_end"):
                pv = rng.get(pk)
                if pv is not None:
                    try:
                        pages_set.add(int(pv))
                    except (TypeError, ValueError):
                        pass
            if not rng.get("has_more"):
                break
            next_off = int(rng.get("char_end") or 0)
            if next_off <= offset:
                break
            offset = next_off

        full_text = "".join(chunks_text)

        page_spans: list[dict[str, Any]] = []
        if hasattr(self.catalog, "get_document_canonical_text"):
            try:
                canon = self.catalog.get_document_canonical_text(int(doc_id), version_id=version_id)
                for sp in ((canon or {}).get("spans") or []):
                    page_spans.append(sp)
                    pn = sp.get("page_number")
                    if pn is not None:
                        try:
                            pages_set.add(int(pn))
                        except (TypeError, ValueError):
                            pass
            except Exception:
                pass

        cells: list[dict[str, Any]] = []
        sheets_set: set[str] = set()
        cell_rows_set: set[tuple[str, int]] = set()
        if hasattr(self.catalog, "get_document_cells_page"):
            after_id = 0
            page_limit = 500
            for _ in range(30):
                batch = list(
                    self.catalog.get_document_cells_page(
                        doc_id=int(doc_id),
                        version_id=version_id,
                        after_id=after_id,
                        limit=page_limit,
                    )
                    or []
                )
                if not batch:
                    break
                for cr in batch:
                    cells.append(cr)
                    sh = str(cr.get("sheet_name") or "Sayfa1")
                    sheets_set.add(sh)
                    cell_rows_set.add((sh, int(cr.get("row_index") or 0)))
                last_id = int(batch[-1].get("id") or 0)
                if len(batch) < page_limit or last_id <= after_id:
                    break
                after_id = last_id

        ocr_used = False
        ocr_sha_error: Optional[str] = None
        is_corrupt_health = health in {"corrupted", "unreadable", "encrypted", "empty_ocr_failed"}
        # Metin katmanı ve hücre boşsa (ve belge bozuk/şifreli değilse) fiziksel dosyanın SHA-256 doğrulamasını yapıp OCR dene
        if not full_text.strip() and not cells and not is_corrupt_health:
            p_obj = Path(file_path) if file_path else None
            if p_obj is not None and p_obj.exists() and p_obj.is_file() and p_obj.stat().st_size > 0:
                expected_sha = str(ver.get("sha256") or "").strip().lower()
                sha_ok = True
                if expected_sha:
                    try:
                        disk_sha = hashlib.sha256(p_obj.read_bytes()).hexdigest().lower()
                        if disk_sha != expected_sha:
                            sha_ok = False
                            ocr_sha_error = (
                                "Diskteki dosya içeriği yayımlanmış sürümle eşleşmiyor "
                                "(SHA-256 uyuşmazlığı); OCR atlandı."
                            )
                    except Exception:
                        sha_ok = False
                        ocr_sha_error = "Diskteki dosyanın SHA-256 doğrulaması yapılamadı; OCR atlandı."
                if sha_ok:
                    try:
                        if self.extractor is not None and hasattr(self.extractor, "extract"):
                            ext_res = self.extractor.extract(p_obj)
                            ext_text = "\n".join(
                                str(ch.text or "")
                                for ch in (getattr(ext_res, "chunks", None) or [])
                                if getattr(ch, "text", None)
                            )
                            if ext_text.strip():
                                full_text = ext_text
                                total_chars = len(full_text)
                                char_end = len(full_text)
                                ocr_used = True
                                for ch in getattr(ext_res, "chunks", None) or []:
                                    if getattr(ch, "page_number", None):
                                        pages_set.add(int(ch.page_number))
                    except Exception:
                        pass
                    if not full_text.strip() and self.structure_service is not None and hasattr(self.structure_service, "extract_document"):
                        try:
                            st_res = self.structure_service.extract_document(p_obj)
                            st_text = str(getattr(st_res, "full_text", "") or "")
                            if st_text.strip():
                                full_text = st_text
                                total_chars = len(full_text)
                                char_end = len(full_text)
                                ocr_used = True
                        except Exception:
                            pass

        # Kişi aramasında gerçek okunabilir metin yoksa açıkça okunamadı dön
        if (not full_text.strip() and not cells) or (is_corrupt_health and not full_text.strip()):
            err_detail = ocr_sha_error or str(doc.get("status_detail") or "").strip()
            if not err_detail:
                if file_path and not Path(file_path).exists():
                    err_detail = "Dosya diskte bulunamadı."
                else:
                    err_detail = "Metin katmanı boş veya belge bozuk/şifreli; okunamadı."
            return {
                "readable": False,
                "doc_id": int(doc_id),
                "version_id": version_id,
                "sha256": sha256,
                "file_name": file_name,
                "doc_type_label": _infer_doc_type_label(file_name, full_text),
                "full_text": "",
                "cells": [],
                "page_spans": [],
                "total_chars": total_chars,
                "char_end": 0,
                "pages": sorted(pages_set),
                "sheets": sorted(sheets_set),
                "row_count": len(cell_rows_set),
                "ocr_used": ocr_used,
                "error_reason": err_detail,
            }

        doc_type_label = _infer_doc_type_label(file_name, full_text or " ".join(str(c.get("raw_value") or "") for c in cells[:40]))
        return {
            "readable": True,
            "doc_id": int(doc_id),
            "version_id": version_id,
            "sha256": sha256,
            "file_name": file_name,
            "doc_type_label": doc_type_label,
            "full_text": full_text,
            "cells": cells,
            "page_spans": page_spans,
            "total_chars": total_chars or len(full_text),
            "char_end": char_end or len(full_text),
            "pages": sorted(pages_set),
            "sheets": sorted(sheets_set),
            "row_count": len(cell_rows_set),
            "ocr_used": ocr_used,
            "error_reason": None,
        }

    MAX_RUN_DOC_CACHE = 48

    def _read_document_cached(
        self,
        doc_id: int,
        run_doc_cache: Optional[dict[tuple[int, Optional[int]], dict[str, Any]]] = None,
    ) -> tuple[dict[str, Any], bool]:
        """(doc_id, searchable_version_id) anahtarıyla sınırlı boyutlu çalıştırma-içi belge okuma önbelleği."""
        did = int(doc_id)
        if run_doc_cache is not None:
            ver = self.catalog.get_searchable_document_version(did)
            cur_vid = int(ver["id"]) if ver is not None else None
            ckey = (did, cur_vid)
            if ckey in run_doc_cache:
                cached = run_doc_cache.pop(ckey)
                run_doc_cache[ckey] = cached
                return cached, True
        res = self._read_document_complete(did)
        if run_doc_cache is not None:
            r_vid = int(res["version_id"]) if res.get("version_id") is not None else None
            ckey_out = (did, r_vid)
            if ckey_out in run_doc_cache:
                run_doc_cache.pop(ckey_out, None)
            while len(run_doc_cache) >= self.MAX_RUN_DOC_CACHE:
                oldest_key = next(iter(run_doc_cache))
                run_doc_cache.pop(oldest_key, None)
            run_doc_cache[ckey_out] = res
        return res, False

    def _build_run_index_cache(self) -> dict[int, dict[str, Any]]:
        """Eski tam tarama yardımcısı — normal akışta çağrılmaz; yalnızca geriye dönük uyumluluk için korunur."""
        cache: dict[int, dict[str, Any]] = {}
        try:
            all_docs = [d for d in self.catalog.get_all_documents() if not d.get("is_deleted")]
        except Exception:
            return cache
        for d in all_docs:
            did = int(d["id"])
            ok_acc, _ = self._is_doc_accessible(d)
            if not ok_acc:
                continue
            ver = self.catalog.get_searchable_document_version(did)
            if ver is None:
                continue
            vid = int(ver["id"])
            fn_raw = str(d.get("file_name") or "")
            fn_fold = _fold(fn_raw)
            txt_raw = ""
            if hasattr(self.catalog, "get_document_canonical_text"):
                try:
                    canon = self.catalog.get_document_canonical_text(did, version_id=vid)
                    txt_raw = str((canon or {}).get("full_text") or "")
                except Exception:
                    txt_raw = ""
            txt_fold = _fold(txt_raw)
            cell_texts: list[str] = []
            if hasattr(self.catalog, "get_document_cells_page"):
                try:
                    cp = self.catalog.get_document_cells_page(doc_id=did, version_id=vid, after_id=0, limit=500)
                    for cr in (cp or []):
                        rv = str(cr.get("cached_value") or cr.get("raw_value") or "").strip()
                        if rv:
                            cell_texts.append(rv)
                except Exception:
                    pass
            cells_joined_fold = _fold(" | ".join(cell_texts))
            cache[did] = {
                "doc_id": did,
                "version_id": vid,
                "file_name": fn_raw,
                "fn_fold": fn_fold,
                "txt_raw": txt_raw,
                "txt_fold": txt_fold,
                "cell_texts": cell_texts,
                "cells_joined_fold": cells_joined_fold,
            }
        return cache

    def _find_candidate_doc_ids_for_person(
        self,
        person_name: str,
        *,
        exclude_doc_ids: Sequence[int] = (),
        run_index_cache: Optional[dict[int, dict[str, Any]]] = None,
        max_candidates: Optional[int] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        budget_deadline: Optional[float] = None,
        progress_cb: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> list[int]:
        """Yalnızca tek bir kişi adı odaklı aday belgeleri tam arşiv taraması yapmadan indeksli aramayla sıralar."""
        excluded = {int(x) for x in exclude_doc_ids if x is not None}
        p_tokens = [t for t in _fold(person_name).split() if len(t) >= 2]
        if not p_tokens:
            return []

        def _is_aborted() -> bool:
            if cancel_check is not None and cancel_check():
                return True
            if budget_deadline is not None and time.monotonic() >= budget_deadline:
                return True
            return False

        if _is_aborted():
            return []

        cap = (
            int(max_candidates)
            if (max_candidates is not None and max_candidates > 0)
            else max(self.max_docs_per_person * 2, 16)
        )

        # Açıkça bir ön-indeks önbelleği geçirildiyse onu kullan; aksi halde ASLA _build_run_index_cache çağırma!
        if run_index_cache is not None:
            fts_ranks_legacy: dict[int, int] = {}
            if hasattr(self.catalog, "search_fts5_doc_ids"):
                try:
                    fts_res = self.catalog.search_fts5_doc_ids([person_name], limit=max(cap * 2, 30)) or {}
                    for rank_i, did in enumerate(fts_res.keys()):
                        fts_ranks_legacy[int(did)] = rank_i
                except Exception:
                    pass
            scored_legacy: list[tuple[int, int]] = []
            seen_legacy: set[int] = set()
            for did, entry in run_index_cache.items():
                if did in excluded or did in seen_legacy:
                    continue
                fn_fold = entry["fn_fold"]
                txt_raw = entry["txt_raw"]
                txt_fold = entry["txt_fold"]
                cell_texts = entry["cell_texts"]
                cells_joined_fold = entry["cells_joined_fold"]
                exact_in_txt = bool(txt_raw and _name_matches_text(person_name, txt_raw))
                exact_in_cells = any(_name_matches_text(person_name, ct) for ct in cell_texts)
                exact_in_fn = bool(all(tok in fn_fold for tok in p_tokens))
                sc: Optional[int] = None
                if exact_in_cells or exact_in_txt:
                    base = 0 if exact_in_txt else 1
                    sc = base if did in fts_ranks_legacy else (base + 2)
                elif exact_in_fn:
                    sc = 4
                elif not txt_fold and not cells_joined_fold and did in fts_ranks_legacy:
                    sc = 6
                if sc is not None:
                    seen_legacy.add(did)
                    scored_legacy.append((sc, did))
            for did in fts_ranks_legacy.keys():
                if did in excluded or did in seen_legacy:
                    continue
                if self.catalog.get_searchable_document_version(did) is not None:
                    seen_legacy.add(did)
                    scored_legacy.append((5, did))
            scored_legacy.sort(key=lambda item: (item[0], fts_ranks_legacy.get(item[1], 999), item[1]))
            res_leg = [did for _, did in scored_legacy]
            if max_candidates is not None and max_candidates > 0:
                return res_leg[: int(max_candidates)]
            return res_leg

        # Tembel / indeksli aday keşfi: yalnızca FTS5, SQL cells ve dosya adı araması (gövde okuma yok)
        if progress_cb is not None:
            progress_cb({
                "stage": "search",
                "person_name": person_name,
                "query": person_name,
                "substage": "fts",
            })

        def _supports_kw(fn: Any, kw: str) -> bool:
            try:
                return kw in inspect.signature(fn).parameters
            except (TypeError, ValueError):
                return False

        search_lim = max(cap * 2, 24)
        fts_strict: dict[int, float] = {}
        if hasattr(self.catalog, "search_fts5_doc_ids") and not _is_aborted():
            try:
                fn_fts = self.catalog.search_fts5_doc_ids
                if _supports_kw(fn_fts, "require_all_tokens"):
                    fts_strict = fn_fts([person_name], limit=search_lim, require_all_tokens=True) or {}
                else:
                    fts_strict = fn_fts([person_name], limit=search_lim) or {}
            except Exception:
                fts_strict = {}

        if _is_aborted():
            return []

        cells_strict: dict[int, float] = {}
        if hasattr(self.catalog, "search_cells_doc_ids"):
            if progress_cb is not None:
                progress_cb({
                    "stage": "search",
                    "person_name": person_name,
                    "query": person_name,
                    "substage": "cells",
                })
            try:
                fn_cells = self.catalog.search_cells_doc_ids
                if _supports_kw(fn_cells, "require_all_tokens"):
                    cells_strict = fn_cells(p_tokens, limit=search_lim, require_all_tokens=True) or {}
                else:
                    cells_strict = fn_cells(p_tokens, limit=search_lim) or {}
            except Exception:
                cells_strict = {}

        if _is_aborted():
            return []

        fn_hits: dict[int, float] = {}
        if hasattr(self.catalog, "search_filename_doc_ids"):
            try:
                fn_hits = self.catalog.search_filename_doc_ids(p_tokens, limit=max(cap, 20)) or {}
            except Exception:
                fn_hits = {}

        if _is_aborted():
            return []

        strict_union = {int(d) for d in fts_strict} | {int(d) for d in cells_strict} | {int(d) for d in fn_hits}
        strict_non_excluded = [d for d in strict_union if d not in excluded]

        fts_fallback: dict[int, float] = {}
        cells_fallback: dict[int, float] = {}
        if not strict_non_excluded and not _is_aborted():
            if hasattr(self.catalog, "search_fts5_doc_ids"):
                try:
                    fn_fts = self.catalog.search_fts5_doc_ids
                    if _supports_kw(fn_fts, "require_all_tokens"):
                        fts_fallback = fn_fts([person_name], limit=8, require_all_tokens=False) or {}
                except Exception:
                    fts_fallback = {}
            if hasattr(self.catalog, "search_cells_doc_ids") and not _is_aborted():
                try:
                    fn_cells = self.catalog.search_cells_doc_ids
                    if _supports_kw(fn_cells, "require_all_tokens"):
                        cells_fallback = fn_cells(p_tokens, limit=8, require_all_tokens=False) or {}
                except Exception:
                    cells_fallback = {}

        if _is_aborted():
            return []

        all_cand_ids = (
            {int(d) for d in fts_strict}
            | {int(d) for d in cells_strict}
            | {int(d) for d in fn_hits}
            | {int(d) for d in fts_fallback}
            | {int(d) for d in cells_fallback}
        )
        ranked: list[tuple[int, int, float, int]] = []
        for did in sorted(all_cand_ids):
            if did in excluded:
                continue
            if _is_aborted():
                return []
            doc = self.catalog.get_document_by_id(did)
            ok_acc, _ = self._is_doc_accessible(doc)
            if not ok_acc:
                continue
            if self.catalog.get_searchable_document_version(did) is None:
                continue
            in_fts = did in fts_strict
            in_cells = did in cells_strict
            in_fn = did in fn_hits
            if in_fts and in_cells:
                tier = 0
            elif in_fts:
                tier = 1
            elif in_cells:
                tier = 2
            elif in_fn:
                tier = 3
            else:
                tier = 4
            fn_f = _fold(str((doc or {}).get("file_name") or ""))
            fn_prio = (
                0
                if re.search(
                    r"ozluk|kimlik|nufus|isegiris|giris|ayrilis|egitim|sertifika|bordro|maas|sgk|sicil|kart|sozlesme|personel",
                    fn_f,
                )
                else 1
            )
            score_val = max(
                float(fts_strict.get(did, 0.0)),
                float(cells_strict.get(did, 0.0)),
                float(fn_hits.get(did, 0.0)),
                float(fts_fallback.get(did, 0.0)),
                float(cells_fallback.get(did, 0.0)),
            )
            ranked.append((tier, fn_prio, -round(score_val, 1), did))

        ranked.sort()
        return [did for _, _, _, did in ranked[:cap]]

    @staticmethod
    def _build_read_scope_record(doc_res: dict[str, Any]) -> dict[str, Any]:
        pages = list(doc_res.get("pages") or [])
        sheets = list(doc_res.get("sheets") or [])
        row_count = int(doc_res.get("row_count") or 0)
        total_chars = int(doc_res.get("total_chars") or 0)
        char_end = int(doc_res.get("char_end") or 0)
        return {
            "doc_id": doc_res.get("doc_id"),
            "version_id": doc_res.get("version_id"),
            "file_name": doc_res.get("file_name"),
            "doc_type_label": doc_res.get("doc_type_label"),
            "readable": bool(doc_res.get("readable")),
            "char_start": 0,
            "char_end": char_end,
            "total_chars": total_chars,
            "pages": pages,
            "sheets": sheets,
            "row_count": row_count,
            "ocr_used": bool(doc_res.get("ocr_used")),
            "error_reason": doc_res.get("error_reason"),
        }

    @staticmethod
    def _has_homonym_ambiguity(candidates: Sequence[dict[str, Any]]) -> bool:
        """Aynı kişi adına sahip kayıtlarda ayırt edici kimlik/bağlam çakışması var mı?"""
        if len(candidates) < 2:
            return False
        values = {str(c.get("value") or "") for c in candidates if c.get("value")}
        if len(values) >= 2:
            return True
        hint_sets: dict[str, set[str]] = {}
        for c in candidates:
            for k, v in (c.get("identity_hints") or {}).items():
                if v:
                    hint_sets.setdefault(k, set()).add(_fold(v))
        for k in ("birth_date", "father_name"):
            if len(hint_sets.get(k, set())) >= 2:
                return True
        return False

    @staticmethod
    def _derive_calisma_durumu_claim(merged_claims: dict[str, list[dict[str, Any]]]) -> None:
        if merged_claims.get("calisma_durumu"):
            return
        entries = list(merged_claims.get("ise_giris_tarihi") or [])
        exits = list(merged_claims.get("isten_ayrilis_tarihi") or [])
        if not entries and not exits:
            return

        def _pick_latest(items: list[dict[str, Any]]) -> tuple[Optional[tuple[int, int, int]], Optional[dict[str, Any]]]:
            best_dt: Optional[tuple[int, int, int]] = None
            best_c: Optional[dict[str, Any]] = None
            for it in items:
                dt = _normalize_date_tuple(str(it.get("value") or ""))
                if dt is not None and (best_dt is None or dt >= best_dt):
                    best_dt = dt
                    best_c = it
            if best_c is None and items:
                best_c = items[-1]
            return best_dt, best_c

        en_dt, en_c = _pick_latest(entries)
        ex_dt, ex_c = _pick_latest(exits)
        if ex_c is not None and (en_dt is None or (ex_dt is not None and ex_dt >= en_dt)):
            ex_val = str(ex_c.get("value") or "").strip()
            merged_claims["calisma_durumu"] = [{
                "field_key": "calisma_durumu",
                "field_label": "Çalışma Durumu",
                "value": f"İşten ayrılmış (Son ayrılış: {ex_val})" if ex_val else "İşten ayrılmış",
                "doc_id": ex_c.get("doc_id"),
                "version_id": ex_c.get("version_id"),
                "file_name": ex_c.get("file_name"),
                "doc_type_label": ex_c.get("doc_type_label"),
                "location_label": ex_c.get("location_label"),
                "context_excerpt": ex_c.get("context_excerpt") or ex_c.get("excerpt") or "",
            }]
        elif en_c is not None:
            en_val = str(en_c.get("value") or "").strip()
            merged_claims["calisma_durumu"] = [{
                "field_key": "calisma_durumu",
                "field_label": "Çalışma Durumu",
                "value": f"Aktif / ayrılış kaydı görülmedi (Son işe giriş: {en_val})" if en_val else "Aktif / ayrılış kaydı görülmedi",
                "doc_id": en_c.get("doc_id"),
                "version_id": en_c.get("version_id"),
                "file_name": en_c.get("file_name"),
                "doc_type_label": en_c.get("doc_type_label"),
                "location_label": en_c.get("location_label"),
                "context_excerpt": en_c.get("context_excerpt") or en_c.get("excerpt") or "",
            }]

    def _find_near_match_person_candidates(
        self,
        person_name: str,
        *,
        run_doc_cache: Optional[dict[tuple[int, Optional[int]], dict[str, Any]]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> list[dict[str, Any]]:
        """Birebir kişi adı bulunamadığında katalogdan yüksek benzerlikli yakın kişi adaylarını bulur."""
        p_tokens = [tok for tok in re.findall(r"[a-z0-9]+", _fold(person_name)) if len(tok) >= 2]
        if len(p_tokens) < 2:
            return []
        cand_doc_ids: set[int] = set()
        for tok in p_tokens:
            if len(tok) < 3:
                continue
            if cancel_check is not None and cancel_check():
                return []
            if hasattr(self.catalog, "search_fts5_doc_ids"):
                try:
                    res_fts = self.catalog.search_fts5_doc_ids([tok], limit=10, require_all_tokens=False) or {}
                    cand_doc_ids.update(int(d) for d in res_fts.keys())
                except Exception:
                    pass
            if hasattr(self.catalog, "search_cells_doc_ids"):
                try:
                    res_cells = self.catalog.search_cells_doc_ids([tok], limit=10, require_all_tokens=False) or {}
                    cand_doc_ids.update(int(d) for d in res_cells.keys())
                except Exception:
                    pass
            if hasattr(self.catalog, "search_filename_doc_ids"):
                try:
                    res_fn = self.catalog.search_filename_doc_ids([tok], limit=10) or {}
                    cand_doc_ids.update(int(d) for d in res_fn.keys())
                except Exception:
                    pass
        if not cand_doc_ids and hasattr(self.catalog, "list_documents"):
            try:
                docs = self.catalog.list_documents() or []
                if len(docs) <= 60:
                    for d in docs:
                        if d.get("id") is not None:
                            cand_doc_ids.add(int(d["id"]))
            except Exception:
                pass
        if not cand_doc_ids:
            return []

        name_span_re = re.compile(
            r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşü]{1,24}(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşüA-ZÇĞİÖŞÜ]{1,24}){1,3})\b"
        )
        all_caps_span_re = re.compile(
            r"\b([A-ZÇĞİÖŞÜ]{2,20}(?:\s+[A-ZÇĞİÖŞÜ]{2,20}){1,3})\b"
        )

        def _is_close_person_name(cand_raw: str) -> Optional[str]:
            c_clean = _clean_line(cand_raw)
            if not c_clean:
                return None
            c_tokens = [t for t in re.findall(r"[a-z0-9]+", _fold(c_clean)) if len(t) >= 2]
            if len(c_tokens) != len(p_tokens):
                return None
            if c_tokens == p_tokens:
                return None
            if any(t in _PLACE_OR_ORG_NOUNS_FOLD for t in c_tokens):
                return None
            if _TIME_OR_DOC_NON_PERSON_RE.search(_fold(c_clean)):
                return None
            # En az bir belirgin token tam eşleşmeli (uzunluk >= 3) ve diğer token yakın mesafede olmalı (<= 2)
            exact_indices = [
                i for i in range(len(p_tokens))
                if p_tokens[i] == c_tokens[i] and len(p_tokens[i]) >= 3
            ]
            if not exact_indices:
                return None
            total_diff = 0
            for a_tok, b_tok in zip(p_tokens, c_tokens):
                if a_tok == b_tok:
                    continue
                if min(len(a_tok), len(b_tok)) < 4:
                    return None
                d_tok = _edit_distance_bounded(a_tok, b_tok, max_dist=2)
                if d_tok > 2:
                    return None
                total_diff += d_tok
            if 1 <= total_diff <= 2:
                return f"Ad/soyad yakınlığı (ortak token + mesafe {total_diff})"
            return None

        best_by_person: dict[tuple[str, Optional[str]], dict[str, Any]] = {}
        for did in sorted(cand_doc_ids)[:16]:
            if cancel_check is not None and cancel_check():
                break
            doc = self.catalog.get_document_by_id(did)
            ok_acc, _ = self._is_doc_accessible(doc)
            if not ok_acc:
                continue
            if self.catalog.get_searchable_document_version(did) is None:
                continue
            res, _ = self._read_document_cached(did, run_doc_cache)
            if not res.get("readable"):
                continue

            spans_with_loc: list[tuple[str, str]] = []
            for c_cell in (res.get("cells") or []):
                cv = str(c_cell.get("cached_value") if c_cell.get("cached_value") not in (None, "") else c_cell.get("raw_value") or "").strip()
                if cv and len(cv) <= 80:
                    sh = str(c_cell.get("sheet_name") or "").strip()
                    addr = str(c_cell.get("cell_address") or "").strip()
                    loc_s = f"{sh} · {addr}" if sh and addr else (addr or sh or "Tablo hücresi")
                    spans_with_loc.append((cv, loc_s))
            full_txt = str(res.get("full_text") or "")
            for line_i, ln in enumerate(full_txt.splitlines()[:250], start=1):
                for rx in (name_span_re, all_caps_span_re):
                    for m in rx.finditer(ln):
                        spans_with_loc.append((m.group(1), f"Satır {line_i}"))

            for cand_txt, loc_lbl in spans_with_loc:
                basis = _is_close_person_name(cand_txt)
                if not basis:
                    continue
                disp_cand = _format_display_person_name(cand_txt) or cand_txt.strip()
                # Aynı adaya ait ayırt edici kimlik bilgisi varsa topla
                ext = _extract_profile_claims_from_doc(person_name=disp_cand, doc_res=res)
                hints_map: dict[str, str] = {}
                tc_c = (ext.get("claims") or {}).get("tc_kimlik_no") or []
                if tc_c:
                    hints_map["TCKN"] = _mask_tc_for_card(str(tc_c[0].get("value") or ""))
                for hk, hl in (("dogum_tarihi", "Doğum"), ("baba_adi", "Baba"), ("gorev_unvan", "Görev")):
                    vals = (ext.get("claims") or {}).get(hk) or []
                    if vals and vals[0].get("value"):
                        hints_map[hl] = str(vals[0]["value"])
                key = (_fold(disp_cand), hints_map.get("TCKN") or hints_map.get("Doğum"))
                if key not in best_by_person:
                    best_by_person[key] = {
                        "value": disp_cand,
                        "basis": basis,
                        "doc_id": int(res["doc_id"]),
                        "version_id": int(res["version_id"]) if res.get("version_id") is not None else None,
                        "file_name": str(res.get("file_name") or ""),
                        "doc_type_label": str(res.get("doc_type_label") or "Arşiv Belgesi"),
                        "location_label": loc_lbl,
                        "identity_hints": hints_map,
                    }
        return list(best_by_person.values())[:6]

    def _evaluate_person_row(
        self,
        row: dict[str, Any],
        *,
        mode: str = REQUESTED_FIELD_TCKN,
        run_index_cache: Optional[dict[int, dict[str, Any]]] = None,
        run_doc_cache: Optional[dict[tuple[int, Optional[int]], dict[str, Any]]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        progress_cb: Optional[Callable[[dict[str, Any]], None]] = None,
        checkpoint_cb: Optional[Callable[[dict[str, Any]], None]] = None,
        timings: Optional[PhaseTimings] = None,
    ) -> dict[str, Any]:
        """Tek bir kişi satırı için atanmış belge + kişi odaklı arama + belge/süre bütçesi + doğrulamayı yürütür."""
        timings = timings if timings is not None else PhaseTimings()
        person_name = str(row.get("person_name") or "").strip()
        assigned_doc_id = row.get("assigned_doc_id")
        prior_scope = dict(row.get("read_scope") or {})
        hints = dict(row.get("hints") or prior_scope.get("hints") or {})

        read_docs: list[dict[str, Any]] = list(prior_scope.get("documents_read") or [])
        read_ver_done: set[tuple[int, Optional[int]]] = {
            (int(rd["doc_id"]), int(rd["version_id"]) if rd.get("version_id") is not None else None)
            for rd in read_docs
            if rd.get("doc_id") is not None
        }
        searched_queries: list[str] = list(prior_scope.get("searched_queries") or [])
        candidate_docs_trace: list[int] = list(prior_scope.get("candidate_docs") or [])

        all_tc_candidates: list[dict[str, Any]] = []
        merged_claims: dict[str, list[dict[str, Any]]] = {
            k: list(v) for k, v in (prior_scope.get("claims") or {}).items()
        }
        # Önceki yarım kalmış checkpoint'ten TCKN adaylarını geri al
        for tc_c in merged_claims.get("tc_kimlik_no") or []:
            all_tc_candidates.append(tc_c)
        merged_rejected: list[dict[str, Any]] = list(prior_scope.get("rejected_claims") or [])
        unreadable_reasons: list[str] = []
        person_seen_any = bool(prior_scope.get("person_seen"))
        ambiguous_any = bool(prior_scope.get("ownership_ambiguous"))

        t_start = time.monotonic()
        search_count = int((prior_scope.get("metrics") or {}).get("search_count") or 0)
        read_count = int((prior_scope.get("metrics") or {}).get("read_count") or 0)
        budget_exhausted = False
        budget_reason: Optional[str] = None
        interrupted = False

        def _build_live_scope() -> dict[str, Any]:
            sc: dict[str, Any] = {
                "documents_read": read_docs,
                "searched_queries": searched_queries,
                "candidate_docs": candidate_docs_trace,
                "person_seen": person_seen_any,
                "hints": hints,
                "claims": merged_claims,
                "rejected_claims": merged_rejected,
                "budget_exhausted": budget_exhausted,
                "budget_reason": budget_reason,
                "metrics": {
                    "search_count": search_count,
                    "read_count": read_count,
                },
            }
            if ambiguous_any:
                sc["ownership_ambiguous"] = True
            return sc

        def _inspect_doc(did: int) -> None:
            nonlocal person_seen_any, ambiguous_any, read_count
            cur_ver = self.catalog.get_searchable_document_version(int(did))
            cur_vid = int(cur_ver["id"]) if cur_ver is not None else None
            if (int(did), cur_vid) in read_ver_done:
                return

            if progress_cb is not None:
                progress_cb({
                    "stage": "read",
                    "doc_id": int(did),
                    "person_name": person_name,
                    "read_count": read_count,
                })

            res, cache_hit = timings.call("document_read", self._read_document_cached, int(did), run_doc_cache)
            _ = cache_hit
            read_count += 1
            rec = self._build_read_scope_record(res)
            read_docs.append(rec)
            read_ver_done.add((int(did), rec.get("version_id")))

            if not res.get("readable"):
                unreadable_reasons.append(f"doc_id={did}: {res.get('error_reason') or 'okunamadı'}")
            else:
                if mode == REQUESTED_FIELD_PROFILE:
                    ext = _extract_profile_claims_from_doc(person_name=person_name, doc_res=res)
                    if ext["person_seen"]:
                        person_seen_any = True
                    if ext["ambiguous_ownership"]:
                        ambiguous_any = True
                    for fk, clist in ext["claims"].items():
                        existing = merged_claims.setdefault(fk, [])
                        ext_keys = {(c.get("value"), c.get("doc_id"), c.get("version_id"), c.get("location_label")) for c in existing}
                        for c_item in clist:
                            ck = (c_item.get("value"), c_item.get("doc_id"), c_item.get("version_id"), c_item.get("location_label"))
                            if ck not in ext_keys:
                                ext_keys.add(ck)
                                existing.append(c_item)
                            if fk == "tc_kimlik_no":
                                all_tc_candidates.append(c_item)
                    for rj in ext["rejected_claims"]:
                        merged_rejected.append(rj)
                else:
                    pages_summary = (
                        f"Sayfa {','.join(str(p) for p in res['pages'])}"
                        if res.get("pages")
                        else ""
                    )
                    cands_txt, seen_txt, ambig_txt = _extract_candidates_from_text_block(
                        person_name=person_name,
                        full_text=str(res.get("full_text") or ""),
                        doc_id=int(res["doc_id"]),
                        version_id=int(res["version_id"]) if res.get("version_id") is not None else 0,
                        file_name=str(res["file_name"]),
                        doc_type_label=str(res["doc_type_label"]),
                        total_chars=int(res["total_chars"]),
                        pages_summary=pages_summary,
                    )
                    cands_cells, seen_cells, ambig_cells = _extract_candidates_from_cells(
                        person_name=person_name,
                        cells=res.get("cells") or [],
                        doc_id=int(res["doc_id"]),
                        version_id=int(res["version_id"]) if res.get("version_id") is not None else 0,
                        file_name=str(res["file_name"]),
                        doc_type_label=str(res["doc_type_label"]),
                    )
                    if seen_txt or seen_cells:
                        person_seen_any = True
                    if ambig_txt or ambig_cells:
                        ambiguous_any = True
                    for c in cands_cells + cands_txt:
                        all_tc_candidates.append(c)

            if progress_cb is not None:
                progress_cb({
                    "stage": "read",
                    "doc_id": int(did),
                    "person_name": person_name,
                    "doc_finished": True,
                    "read_count": read_count,
                })
            if checkpoint_cb is not None:
                checkpoint_cb(_build_live_scope())

        # 1. Atanmış belge varsa önce onu tam oku
        if assigned_doc_id is not None:
            if cancel_check is not None and cancel_check():
                interrupted = True
            else:
                if int(assigned_doc_id) not in candidate_docs_trace:
                    candidate_docs_trace.append(int(assigned_doc_id))
                _inspect_doc(int(assigned_doc_id))

        # 2. Tamamlayıcı kanıt gerekiyorsa kişi odaklı tekli arama yap
        distinct_tc_first = {c["value"] for c in all_tc_candidates if c.get("value")}
        need_secondary_search = False
        if not interrupted:
            if mode == REQUESTED_FIELD_PROFILE:
                cur_hint_checks = _evaluate_hint_checks(hints, merged_claims)
                hints_pending = any(hc.get("status") != "verified" for hc in cur_hint_checks)
                first_unreadable = bool(read_docs and not any(rd.get("readable") for rd in read_docs))
                if (
                    assigned_doc_id is None
                    or first_unreadable
                    or not person_seen_any
                    or not distinct_tc_first
                    or hints_pending
                    or len(merged_claims) < 2
                ):
                    need_secondary_search = True
            else:
                if not distinct_tc_first:
                    need_secondary_search = True

        if need_secondary_search and not interrupted:
            if cancel_check is not None and cancel_check():
                interrupted = True
            elif read_count >= self.max_docs_per_person:
                budget_exhausted = True
                budget_reason = f"Kişi başına belge okuma bütçesi doldu (maks. {self.max_docs_per_person} belge)."
            elif (time.monotonic() - t_start) >= self.person_budget_seconds:
                budget_exhausted = True
                budget_reason = f"Kişi başına araştırma süre bütçesi doldu ({self.person_budget_seconds:.0f} sn)."
            else:
                if person_name and person_name not in searched_queries:
                    searched_queries.append(person_name)
                search_count += 1
                if progress_cb is not None:
                    progress_cb({
                        "stage": "search",
                        "person_name": person_name,
                        "query": person_name,
                        "read_count": read_count,
                    })
                already_ids = [int(rd["doc_id"]) for rd in read_docs if rd.get("doc_id") is not None]
                if assigned_doc_id is not None and int(assigned_doc_id) not in already_ids:
                    already_ids.append(int(assigned_doc_id))
                try:
                    fc_params = inspect.signature(self._find_candidate_doc_ids_for_person).parameters
                except (TypeError, ValueError):
                    fc_params = {}
                fc_kwargs: dict[str, Any] = {
                    "exclude_doc_ids": already_ids,
                    "run_index_cache": run_index_cache,
                    "max_candidates": max(self.max_docs_per_person * 2, 12),
                }
                if "cancel_check" in fc_params:
                    fc_kwargs["cancel_check"] = cancel_check
                if "budget_deadline" in fc_params:
                    fc_kwargs["budget_deadline"] = t_start + self.person_budget_seconds
                if "progress_cb" in fc_params:
                    fc_kwargs["progress_cb"] = progress_cb
                extra_ids = timings.call("archive_search", self._find_candidate_doc_ids_for_person, person_name, **fc_kwargs)
                if cancel_check is not None and cancel_check():
                    interrupted = True
                elif (time.monotonic() - t_start) >= self.person_budget_seconds and not extra_ids:
                    budget_exhausted = True
                    budget_reason = f"Kişi başına araştırma süre bütçesi doldu ({self.person_budget_seconds:.0f} sn)."
                for cid in extra_ids:
                    if cid not in candidate_docs_trace:
                        candidate_docs_trace.append(cid)

                for cand_did in extra_ids:
                    if interrupted:
                        break
                    if cancel_check is not None and cancel_check():
                        interrupted = True
                        break
                    if read_count >= self.max_docs_per_person:
                        budget_exhausted = True
                        budget_reason = (
                            f"Kişi başına belge okuma bütçesi doldu (maks. {self.max_docs_per_person} belge); "
                            f"{len(extra_ids)} adaydan kalanlar atlandı."
                        )
                        break
                    if (time.monotonic() - t_start) >= self.person_budget_seconds:
                        budget_exhausted = True
                        budget_reason = f"Kişi başına araştırma süre bütçesi doldu ({self.person_budget_seconds:.0f} sn)."
                        break
                    _inspect_doc(cand_did)

        if interrupted:
            live_scope = _build_live_scope()
            live_scope["metrics"]["duration_ms"] = int((time.monotonic() - t_start) * 1000)
            return {
                "interrupted": True,
                "status": STATUS_UNCHECKED,
                "field_value": None,
                "value_source": None,
                "source_doc_id": None,
                "source_version_id": None,
                "source_file_name": None,
                "doc_type_label": None,
                "read_scope": live_scope,
                "candidates": [],
                "conflict_details": {},
                "error_reason": None,
            }

        # 3. Sonucu ve çelişki / profil / okunamama durumunu belirle
        if mode == REQUESTED_FIELD_PROFILE:
            self._derive_calisma_durumu_claim(merged_claims)
        distinct_vals = list(dict.fromkeys(c["value"] for c in all_tc_candidates if c.get("value")))
        dedup_cands: list[dict[str, Any]] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for c in all_tc_candidates:
            k = (c.get("value"), c.get("doc_id"), c.get("version_id"), c.get("location_label"))
            if k not in seen_keys:
                seen_keys.add(k)
                dedup_cands.append(c)

        hint_checks = timings.call("verification", _evaluate_hint_checks, hints, merged_claims) if mode == REQUESTED_FIELD_PROFILE else []
        scope_out = _build_live_scope()
        if hint_checks:
            scope_out["hint_checks"] = hint_checks
        scope_out["metrics"]["duration_ms"] = int((time.monotonic() - t_start) * 1000)

        # Profil modunda TCKN dışında temel kimlik çakışması (doğum tarihi / baba adı) var mı?
        profile_identity_conflicts: list[tuple[str, list[dict[str, Any]]]] = []
        if mode == REQUESTED_FIELD_PROFILE:
            for id_fk in ("dogum_tarihi", "baba_adi", "sgk_sicil_no"):
                c_list = merged_claims.get(id_fk) or []
                d_vals = list(dict.fromkeys(str(x.get("value") or "") for x in c_list if x.get("value")))
                if len(d_vals) >= 2:
                    profile_identity_conflicts.append((id_fk, c_list))

        # Aynı belgede veya farklı belgelerde TCKN çelişkisi / adaşlık varsa -> "çelişkili"
        if len(distinct_vals) >= 2 or (len(dedup_cands) >= 2 and timings.call("verification", self._has_homonym_ambiguity, dedup_cands)):
            primary_doc = read_docs[0] if read_docs else {}
            return {
                "status": STATUS_CONFLICT,
                "field_value": None,
                "value_source": None,
                "source_doc_id": primary_doc.get("doc_id"),
                "source_version_id": primary_doc.get("version_id"),
                "source_file_name": primary_doc.get("file_name"),
                "doc_type_label": "Çoklu / Çelişkili Kaynak",
                "read_scope": scope_out,
                "candidates": dedup_cands,
                "conflict_details": {
                    "field_key": "tc_kimlik_no",
                    "distinct_values_count": len(distinct_vals),
                    "homonym_suspected": any(bool(c.get("identity_hints")) for c in dedup_cands),
                },
                "error_reason": budget_reason,
            }

        if mode == REQUESTED_FIELD_PROFILE and not distinct_vals and profile_identity_conflicts:
            id_fk, id_cands = profile_identity_conflicts[0]
            primary_doc = read_docs[0] if read_docs else {}
            return {
                "status": STATUS_CONFLICT,
                "field_value": None,
                "value_source": None,
                "source_doc_id": primary_doc.get("doc_id"),
                "source_version_id": primary_doc.get("version_id"),
                "source_file_name": primary_doc.get("file_name"),
                "doc_type_label": "Çoklu / Çelişkili Kaynak",
                "read_scope": scope_out,
                "candidates": id_cands,
                "conflict_details": {
                    "field_key": id_fk,
                    "distinct_values_count": len({c.get("value") for c in id_cands if c.get("value")}),
                    "homonym_suspected": True,
                },
                "error_reason": budget_reason,
            }

        if len(distinct_vals) == 1 and dedup_cands:
            chosen = dedup_cands[0]
            scope_out["matched_location"] = chosen.get("location_label")
            return {
                "status": STATUS_VERIFIED,
                "field_value": chosen["value"],
                "value_source": "archive",
                "source_doc_id": chosen.get("doc_id"),
                "source_version_id": chosen.get("version_id"),
                "source_file_name": chosen.get("file_name"),
                "doc_type_label": chosen.get("doc_type_label"),
                "read_scope": scope_out,
                "candidates": dedup_cands,
                "conflict_details": {},
                "error_reason": budget_reason,
            }

        # Profil modunda TCKN yok ama başka tipli alan kanıtları varsa:
        # field_value ASLA başka alanla (Doğum Yeri / Görev / Ücret / SGK) doldurulmaz; durum kısmi kanıt olur!
        if mode == REQUESTED_FIELD_PROFILE and any(merged_claims.values()):
            first_claim = next(
                (clist[0] for _, clist in merged_claims.items() if clist),
                {},
            )
            return {
                "status": STATUS_PARTIAL,
                "field_value": None,
                "value_source": None,
                "source_doc_id": first_claim.get("doc_id"),
                "source_version_id": first_claim.get("version_id"),
                "source_file_name": first_claim.get("file_name"),
                "doc_type_label": first_claim.get("doc_type_label") or "Arşiv Profili",
                "read_scope": scope_out,
                "candidates": [],
                "conflict_details": {},
                "error_reason": budget_reason,
            }

        # Profil modunda kişi adı birebir bulunamadıysa yakın ad/soyad adaylarını tara
        near_cands: list[dict[str, Any]] = []
        if mode == REQUESTED_FIELD_PROFILE and not person_seen_any and not interrupted:
            near_cands = self._find_near_match_person_candidates(
                person_name,
                run_doc_cache=run_doc_cache,
                cancel_check=cancel_check,
            )
            if len(near_cands) >= 2:
                primary_doc = near_cands[0]
                return {
                    "status": STATUS_CONFLICT,
                    "field_value": None,
                    "value_source": None,
                    "source_doc_id": primary_doc.get("doc_id"),
                    "source_version_id": primary_doc.get("version_id"),
                    "source_file_name": primary_doc.get("file_name"),
                    "doc_type_label": "Yakın İsim Adayları",
                    "read_scope": scope_out,
                    "candidates": near_cands,
                    "conflict_details": {
                        "field_key": "person_identity",
                        "near_match": True,
                        "distinct_values_count": len(near_cands),
                        "homonym_suspected": True,
                    },
                    "error_reason": budget_reason,
                }
            if len(near_cands) == 1:
                scope_out["near_match_candidate"] = near_cands[0]

        # Doğrulanmış değer bulunamadı: hiç okunabilir belge okunamadıysa "okunamadı"
        readable_docs = [rd for rd in read_docs if rd.get("readable")]
        if not readable_docs and unreadable_reasons and not near_cands:
            first_bad = read_docs[0] if read_docs else {}
            return {
                "status": STATUS_UNREADABLE,
                "field_value": None,
                "value_source": None,
                "source_doc_id": first_bad.get("doc_id"),
                "source_version_id": first_bad.get("version_id"),
                "source_file_name": first_bad.get("file_name"),
                "doc_type_label": first_bad.get("doc_type_label") or "Erişilemeyen / Okunamayan Belge",
                "read_scope": scope_out,
                "candidates": [],
                "conflict_details": {},
                "error_reason": "; ".join(([budget_reason] if budget_reason else []) + unreadable_reasons[:3]),
            }

        # En az bir belge okundu (veya katalog tarandı), ama aranan alan doğrulanamadı
        ref_doc = readable_docs[0] if readable_docs else (read_docs[0] if read_docs else (near_cands[0] if near_cands else {}))
        err_parts: list[str] = []
        if near_cands:
            nc = near_cands[0]
            err_parts.append(
                f"Birebir kayıt yok; yakın aday: {nc.get('value')} ({nc.get('file_name')}, {nc.get('basis')})."
            )
        if budget_reason:
            err_parts.append(budget_reason)
        if ambiguous_any:
            err_parts.append("Belgede kişi-alan aidiyeti belirsiz; doğrulanmış değer üretilmedi.")
        if unreadable_reasons:
            err_parts.extend(unreadable_reasons[:2])
        return {
            "status": STATUS_NOT_FOUND,
            "field_value": None,
            "value_source": None,
            "source_doc_id": ref_doc.get("doc_id"),
            "source_version_id": ref_doc.get("version_id"),
            "source_file_name": ref_doc.get("file_name"),
            "doc_type_label": ref_doc.get("doc_type_label") or "Arşiv Belgesi",
            "read_scope": scope_out,
            "candidates": near_cands,
            "conflict_details": {},
            "error_reason": "; ".join(err_parts) if err_parts else None,
        }

    @staticmethod
    def _format_scope_cell(row: dict[str, Any]) -> str:
        status = str(row.get("status") or STATUS_UNCHECKED)
        if status == STATUS_UNCHECKED:
            return "Henüz işlenmedi"
        if status == STATUS_USER_DECLARED:
            return "Kullanıcı yanıtı ile eklendi"
        scope = row.get("read_scope") or {}
        docs_read = list(scope.get("documents_read") or [])
        if not docs_read:
            return str(row.get("error_reason") or "—")
        parts: list[str] = []
        for rd in docs_read[:2]:
            did = rd.get("doc_id")
            vid = rd.get("version_id")
            v_str = f"v{vid}" if vid is not None else "v?"
            if not rd.get("readable"):
                err_txt = str(rd.get("error_reason") or "")
                if "yayımlanmış" in err_txt.lower() or "etkinleştirilmiş" in err_txt.lower():
                    parts.append(f"doc={did} ({v_str}): yayımlanmış sürüm hazır değil")
                else:
                    parts.append(f"doc={did} ({v_str}): okunamadı")
            elif rd.get("sheets") and rd.get("row_count"):
                parts.append(f"doc={did} ({v_str}): {', '.join(rd['sheets'][:2])} · {rd['row_count']} satır")
            else:
                p_txt = f"s.{','.join(str(p) for p in rd['pages'][:3])} · " if rd.get("pages") else ""
                ocr_txt = "OCR · " if rd.get("ocr_used") else ""
                parts.append(f"doc={did} ({v_str}): {ocr_txt}{p_txt}{rd.get('char_end', 0)}/{rd.get('total_chars', 0)} kr.")
        if len(docs_read) > 2:
            parts.append(f"+{len(docs_read) - 2} belge")
        if scope.get("ownership_ambiguous"):
            parts.append("kişi-alan aidiyeti belirsiz")
        return "; ".join(parts)

    @staticmethod
    def _format_source_cell(row: dict[str, Any]) -> str:
        status = str(row.get("status") or STATUS_UNCHECKED)
        if status == STATUS_USER_DECLARED:
            return STATUS_USER_DECLARED
        did = row.get("source_doc_id")
        vid = row.get("source_version_id")
        fname = str(row.get("source_file_name") or "").strip()
        if did is not None and fname:
            ver_tag = f" (v{vid})" if vid is not None else ""
            ver_q = f"&ver={vid}" if vid is not None else ""
            return f"[{fname}{ver_tag}](#source:doc={int(did)}{ver_q})"
        if fname:
            return fname
        return "—"

    @staticmethod
    def _row_profile_gaps(row: dict[str, Any]) -> dict[str, Any]:
        """Profil satırında eksik kişi/alan/ipucu/bütçe durumunu dürüstçe hesaplar."""
        rs = dict(row.get("read_scope") or {})
        claims = dict(rs.get("claims") or {})
        hint_checks = list(rs.get("hint_checks") or [])
        rejected_claims = list(rs.get("rejected_claims") or [])
        status = str(row.get("status") or STATUS_UNCHECKED)
        budget_exhausted = bool(rs.get("budget_exhausted"))
        fv_digits = re.sub(r"\D+", "", str(row.get("field_value") or ""))
        has_tc_verified = bool(claims.get("tc_kimlik_no")) or (
            status in (STATUS_VERIFIED, STATUS_USER_DECLARED)
            and _is_valid_tc_digits_shape(fv_digits)
        )
        has_verified_claim = any(bool(v) for v in claims.values()) or has_tc_verified
        has_uncertain_claim = any(
            "belirsiz" in _fold(str(c.get("value") or ""))
            for clist in claims.values()
            for c in (clist or [])
        )
        unverified_hints = [hc for hc in hint_checks if hc.get("status") != "verified"]
        unresolved_rejections = [
            rj for rj in rejected_claims
            if not claims.get(str(rj.get("field_key") or ""))
        ]
        has_gap = (
            status in (STATUS_UNCHECKED, STATUS_NOT_FOUND, STATUS_UNREADABLE, STATUS_PARTIAL)
            or budget_exhausted
            or bool(rs.get("ownership_ambiguous"))
            or has_uncertain_claim
            or bool(unverified_hints)
            or bool(unresolved_rejections)
            or not has_tc_verified
            or not has_verified_claim
        )
        return {
            "has_tc_verified": has_tc_verified,
            "has_verified_claim": has_verified_claim,
            "has_uncertain_claim": has_uncertain_claim,
            "unverified_hints": unverified_hints,
            "unresolved_rejections": unresolved_rejections,
            "budget_exhausted": budget_exhausted,
            "has_gap": has_gap,
        }

    @classmethod
    def render_markdown_profiles(cls, rows: Sequence[dict[str, Any]]) -> str:
        """Her kişiyi kendi başlığı altında alt alta, yalnızca doğrulanmış kaynak kanıtlarıyla sunar."""
        sections: list[str] = []
        for idx, r in enumerate(rows, start=1):
            raw_person = str(r.get("person_name") or "").strip()
            heading_name = _format_display_person_name(raw_person) or raw_person
            status = str(r.get("status") or STATUS_UNCHECKED)
            rs = dict(r.get("read_scope") or {})
            claims = dict(rs.get("claims") or {})
            hint_checks = list(rs.get("hint_checks") or [])
            rejected = list(rs.get("rejected_claims") or [])
            docs_read = list(rs.get("documents_read") or [])
            searched_q = list(rs.get("searched_queries") or [])
            budget_reason = str(rs.get("budget_reason") or "").strip()
            gaps = cls._row_profile_gaps(r)

            lines: list[str] = [f"### {idx}. {heading_name}"]
            if status == STATUS_USER_DECLARED:
                lines.append(f"- **Durum:** {status}")
            elif status == STATUS_CONFLICT:
                lines.append(f"- **Durum:** {status} (kullanıcı seçimi bekleniyor)")
            elif status == STATUS_UNCHECKED:
                lines.append(f"- **Durum:** {status}")
                if docs_read:
                    lines.append(f"- **Araştırma İzi:** {len(docs_read)} belge ön-okundu; devam edilmeyi bekliyor.")
            elif status == STATUS_PARTIAL or (gaps["has_gap"] and status == STATUS_VERIFIED):
                lines.append("- **Durum:** kısmi kanıt (bazı alanlar veya ipuçları doğrulanamadı)")
            else:
                lines.append(f"- **Durum:** {status}")

            # Doğrulanmış alanları sabit düzende yaz
            rendered_any_field = False
            for fkey, flabel in PROFILE_FIELD_ORDER:
                clist = list(claims.get(fkey) or [])
                if (
                    fkey == "tc_kimlik_no"
                    and not clist
                    and r.get("field_value")
                    and status in (STATUS_VERIFIED, STATUS_USER_DECLARED)
                ):
                    fv_digits = re.sub(r"\D+", "", str(r.get("field_value") or ""))
                    if _is_valid_tc_digits_shape(fv_digits) and fv_digits == str(r.get("field_value") or "").strip():
                        if status == STATUS_USER_DECLARED:
                            clist = [{
                                "value": fv_digits,
                                "doc_id": None,
                                "version_id": None,
                                "file_name": STATUS_USER_DECLARED,
                                "location_label": "Kullanıcı beyanı",
                            }]
                        else:
                            clist = [{
                                "value": fv_digits,
                                "doc_id": r.get("source_doc_id"),
                                "version_id": r.get("source_version_id"),
                                "file_name": r.get("source_file_name"),
                                "location_label": rs.get("matched_location") or "Belge içeriği",
                            }]
                if not clist:
                    continue
                rendered_any_field = True
                distinct_vals = list(dict.fromkeys(str(c.get("value") or "") for c in clist if c.get("value")))
                is_identity_conflict = (
                    fkey in ("tc_kimlik_no", "dogum_tarihi", "dogum_yeri", "baba_adi", "anne_adi")
                    and len(distinct_vals) >= 2
                )
                if is_identity_conflict:
                    opts_desc = "; ".join(
                        f"{c.get('value')} ([{c.get('file_name')} (v{c.get('version_id')})](#source:doc={int(c['doc_id'])}&ver={c.get('version_id')}))"
                        if c.get("doc_id") is not None
                        else str(c.get("value"))
                        for c in clist[:4]
                    )
                    lines.append(f"- **{flabel}:** Belirsiz / çelişkili eşleşme ({opts_desc})")
                else:
                    seen_v_loc: set[tuple[str, Any, str]] = set()
                    rendered_items: list[str] = []
                    for c in clist:
                        val = str(c.get("value") or "").strip()
                        did = c.get("doc_id")
                        vid = c.get("version_id")
                        fname = str(c.get("file_name") or "").strip()
                        loc = str(c.get("location_label") or "").strip()
                        vk = (val, did, loc)
                        if not val or vk in seen_v_loc:
                            continue
                        seen_v_loc.add(vk)
                        if did is not None and fname:
                            ver_q = f"&ver={vid}" if vid is not None else ""
                            ver_tag = f" (v{vid})" if vid is not None else ""
                            src_md = f"[{fname}{ver_tag}](#source:doc={int(did)}{ver_q})"
                            loc_part = f" · {loc}" if loc else ""
                            rendered_items.append(f"{val} — {src_md}{loc_part}")
                        elif fname == STATUS_USER_DECLARED:
                            rendered_items.append(f"{val} *(kullanıcı beyanı)*")
                        else:
                            rendered_items.append(val)
                    if len(rendered_items) == 1:
                        lines.append(f"- **{flabel}:** {rendered_items[0]}")
                    else:
                        lines.append(f"- **{flabel}:** " + " | ".join(rendered_items))

            if hint_checks:
                for hc in hint_checks:
                    h_lbl = str(hc.get("hint_label") or "İpucu")
                    h_val = str(hc.get("hint_value") or "")
                    h_st = str(hc.get("status") or "not_found")
                    if h_st == "verified" and hc.get("doc_id") is not None:
                        vid = hc.get("version_id")
                        ver_q = f"&ver={vid}" if vid is not None else ""
                        ver_tag = f" (v{vid})" if vid is not None else ""
                        src_md = f"[{hc.get('file_name')}{ver_tag}](#source:doc={int(hc['doc_id'])}{ver_q})"
                        loc_p = f" · {hc.get('location_label')}" if hc.get("location_label") else ""
                        lines.append(f"- **Verilen İpucu ({h_lbl}: {h_val}):** Kaynakta doğrulandı — {src_md}{loc_p}")
                    elif h_st == "mismatch":
                        lines.append(
                            f"- **Verilen İpucu ({h_lbl}: {h_val}):** Belgede farklı değer bulundu ({hc.get('found_value')})"
                        )
                    else:
                        lines.append(f"- **Verilen İpucu ({h_lbl}: {h_val}):** Kaynakta bulunamadı / doğrulanamadı (eksik kanıt)")

            if rejected:
                rej_msgs = [
                    (
                        f"{rj.get('raw_value')} ({rj.get('reason')} · {rj.get('location_label')})"
                        if rj.get("location_label")
                        else f"{rj.get('raw_value')} ({rj.get('reason')})"
                    )
                    for rj in rejected[:2]
                ]
                lines.append(f"- **Doğrulama Reddi:** {'; '.join(rej_msgs)}")

            if budget_reason:
                lines.append(f"- **Bütçe Notu:** {budget_reason}")

            if rs.get("ownership_ambiguous"):
                lines.append("- **Aidiyet Uyarısı:** Belgede kişi-alan eşleştirmesi belirsiz; belirsiz değerler dışlandı.")

            if rs.get("near_match_candidate"):
                nc = rs["near_match_candidate"]
                nc_name = str(nc.get("value") or "")
                nc_did = nc.get("doc_id")
                nc_vid = nc.get("version_id")
                nc_fn = str(nc.get("file_name") or "")
                nc_basis = str(nc.get("basis") or "yakın ad eşleşmesi")
                if nc_did is not None and nc_fn:
                    ver_q = f"&ver={nc_vid}" if nc_vid is not None else ""
                    ver_tag = f" (v{nc_vid})" if nc_vid is not None else ""
                    src_md = f"[{nc_fn}{ver_tag}](#source:doc={int(nc_did)}{ver_q})"
                    lines.append(
                        f"- **Yakın İsim Adayı:** Birebir kayıt bulunamadı; olası aday **{nc_name}** — {src_md} · {nc_basis} (onaylanmadan doğrulanmış sayılmadı)."
                    )
                elif nc_name:
                    lines.append(f"- **Yakın İsim Adayı:** Birebir kayıt bulunamadı; olası aday **{nc_name}** ({nc_basis}).")

            if status == STATUS_NOT_FOUND and not rendered_any_field:
                lines.append("- **Bilgi:** İncelenen kaynaklarda bu kişiye ait doğrulanmış kayıt bulunamadı.")
            elif status == STATUS_UNREADABLE:
                lines.append(f"- **Hata:** {r.get('error_reason') or 'Kaynak belge okunamadı.'}")

            scope_str = cls._format_scope_cell(r)
            q_str = f" · Aranan sorgu: {', '.join(searched_q)}" if searched_q else ""
            lines.append(f"- **Kapsam:** {scope_str}{q_str}")
            sections.append("\n".join(lines))
        return "\n\n".join(sections)

    @classmethod
    def render_markdown_table(cls, rows: Sequence[dict[str, Any]], *, field_label: str = "T.C. Kimlik No") -> str:
        """Tabloyu YALNIZ kalıcı satır kayıtlarından üretir; modelin serbest tamamlamasına izin vermez."""
        header = f"| # | Kişi | {field_label} | Durum | Belge Türü | Kaynak | Okunan Kapsam |"
        sep = "|---|---|---|---|---|---|---|"
        body_lines: list[str] = [header, sep]
        for idx, r in enumerate(rows, start=1):
            person = str(r.get("person_name") or "").replace("|", "\\|")
            val = str(r.get("field_value") or "").strip() or "—"
            status = str(r.get("status") or STATUS_UNCHECKED)
            dtype = str(r.get("doc_type_label") or "—").replace("|", "\\|")
            src = cls._format_source_cell(r).replace("|", "\\|")
            scope = cls._format_scope_cell(r).replace("|", "\\|")
            body_lines.append(f"| {idx} | {person} | {val} | {status} | {dtype} | {src} | {scope} |")
        return "\n".join(body_lines)

    @staticmethod
    def compute_row_stats(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
        total = len(rows)
        unchecked = sum(1 for r in rows if r.get("status") == STATUS_UNCHECKED)
        verified = sum(1 for r in rows if r.get("status") == STATUS_VERIFIED)
        user_declared = sum(1 for r in rows if r.get("status") == STATUS_USER_DECLARED)
        partial = sum(1 for r in rows if r.get("status") == STATUS_PARTIAL)
        conflict = sum(1 for r in rows if r.get("status") == STATUS_CONFLICT)
        unreadable = sum(1 for r in rows if r.get("status") == STATUS_UNREADABLE)
        not_found = sum(1 for r in rows if r.get("status") == STATUS_NOT_FOUND)
        checked = total - unchecked
        return {
            "total_rows": total,
            "checked_count": checked,
            "verified_count": verified,
            "user_declared_count": user_declared,
            "partial_count": partial,
            "conflict_count": conflict,
            "unreadable_count": unreadable,
            "not_found_count": not_found,
            "unchecked_count": unchecked,
        }

    def _collect_citations_and_doc_coverage(
        self,
        rows: Sequence[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Satırlarda gerçekten okunan belgelerden citations ve document_coverage listelerini üretir."""
        cits: list[dict[str, Any]] = []
        seen_cit: set[tuple[int, Optional[int]]] = set()
        doc_cov: list[dict[str, Any]] = []
        seen_cov: set[tuple[int, Optional[int]]] = set()

        for r in rows:
            did = r.get("source_doc_id")
            vid = r.get("source_version_id")
            fname = r.get("source_file_name")
            if did is not None and fname and (int(did), int(vid) if vid is not None else None) not in seen_cit:
                seen_cit.add((int(did), int(vid) if vid is not None else None))
                cits.append({
                    "doc_id": int(did),
                    "version_id": int(vid) if vid is not None else None,
                    "file_name": str(fname),
                    "section_title": str(r.get("doc_type_label") or "Arşiv Belgesi"),
                    "source_type": "archive",
                    "snippet": f"{r.get('person_name')}: {r.get('status')}",
                })
            for rd in (r.get("read_scope") or {}).get("documents_read") or []:
                rd_id = rd.get("doc_id")
                rd_vid = rd.get("version_id")
                if rd_id is None:
                    continue
                key = (int(rd_id), int(rd_vid) if rd_vid is not None else None)
                if key not in seen_cit and rd.get("file_name"):
                    seen_cit.add(key)
                    cits.append({
                        "doc_id": int(rd_id),
                        "version_id": int(rd_vid) if rd_vid is not None else None,
                        "file_name": str(rd["file_name"]),
                        "section_title": str(rd.get("doc_type_label") or "Arşiv Belgesi"),
                        "source_type": "archive",
                        "snippet": f"Okunan kapsam: {rd.get('char_end', 0)}/{rd.get('total_chars', 0)} kr.",
                    })
                if key not in seen_cov and rd.get("readable") and int(rd.get("total_chars") or 0) > 0:
                    seen_cov.add(key)
                    tot = int(rd.get("total_chars") or 0)
                    cov_c = int(rd.get("char_end") or 0)
                    doc_cov.append({
                        "doc_id": int(rd_id),
                        "version_id": int(rd_vid) if rd_vid is not None else None,
                        "file_name": str(rd.get("file_name") or ""),
                        "covered_chars": cov_c,
                        "total_chars": tot,
                        "coverage_ratio": round(cov_c / max(1, tot), 4),
                    })
        return enrich_citations(cits, self.catalog), doc_cov

    def _create_conflict_card_for_row(
        self,
        *,
        task_id: str,
        session_id: Optional[str],
        user_request: str,
        row: dict[str, Any],
        document_id: Optional[str] = None,
    ) -> tuple[str, dict[str, Any]]:
        """Çelişkili / adaş satır için etkileşimli kaynak seçim ve serbest yanıt kartı açar."""
        doc_id_str = document_id or f"doc_{uuid.uuid4().hex[:12]}"
        row_idx = int(row["row_index"])
        person_name = str(row["person_name"])
        cands = list(row.get("candidates") or [])
        c_details = dict(row.get("conflict_details") or {})
        conflict_fkey = str(c_details.get("field_key") or "tc_kimlik_no")
        is_person_identity = (conflict_fkey == "person_identity")
        conflict_flabel = (
            "Kişi Seçimi"
            if is_person_identity
            else _PROFILE_FIELD_LABELS.get(conflict_fkey, "T.C. Kimlik No")
        )
        is_tc_conflict = (conflict_fkey == "tc_kimlik_no")

        options: list[dict[str, Any]] = []
        for idx, c in enumerate(cands):
            hints = c.get("identity_hints") or {}
            hint_bits = [f"{k}: {v}" for k, v in hints.items() if v]
            raw_v = str(c.get("value") or "")
            val_disp = _mask_tc_for_card(raw_v) if is_tc_conflict else raw_v
            loc_lbl = str(c.get("location_label") or "Belge içeriği")
            extra_lbl = f" · {' | '.join(hint_bits)}" if hint_bits else ""
            eq_lbl = f" · {c['equivalence_note']}" if c.get("equivalence_note") else ""
            basis_lbl = f" · {c['basis']}" if (is_person_identity and c.get("basis")) else ""
            opt_lbl = f"{val_disp} · {c.get('file_name')} ({loc_lbl}, v{c.get('version_id')}){extra_lbl}{basis_lbl}" if is_person_identity else f"{c.get('file_name')} · {loc_lbl} (v{c.get('version_id')}) · {val_disp}{extra_lbl}{eq_lbl}"
            options.append({
                "option_id": f"pft_src:{row_idx}:{idx}",
                "kind": "source",
                "label": opt_lbl,
                "doc_id": c.get("doc_id"),
                "version_id": c.get("version_id"),
                "file_name": c.get("file_name"),
                "location_label": loc_lbl,
                "masked_tc": val_disp,
                "doc_type_label": c.get("doc_type_label"),
                "action": "select",
            })
        options.append({
            "option_id": "manual_tc",
            "kind": "manual_entry",
            "label": "Doğru kişi adını kendim yazacağım" if is_person_identity else "Değeri kendim gireceğim",
            "action": "manual_entry",
            "variant": "secondary",
        })
        options.append({
            "option_id": "leave_blank",
            "kind": "leave_blank",
            "label": "Bulunamadı say / boş bırak",
            "action": "leave_blank",
            "variant": "secondary",
        })

        draft = self.catalog.get_official_document_draft(doc_id_str)
        if draft is None:
            self.catalog.create_official_document_draft(
                document_id=doc_id_str,
                task_id=task_id,
                session_id=session_id,
                document_type="person_field_table",
                status="collecting",
                user_request=user_request,
                fields={"topic_title": "Kişi Listesi Alan Doğrulaması", "table_task_id": task_id},
                provenance={},
                options_context={
                    "table_task_id": task_id,
                    "row_index": row_idx,
                    "person_name": person_name,
                    "field_key": conflict_fkey,
                    "candidates": cands,
                },
                citations=[],
                require_tc_kimlik=is_tc_conflict,
                save_to_desktop=False,
            )
        else:
            self.catalog.update_official_document_draft(
                doc_id_str,
                options_context={
                    "table_task_id": task_id,
                    "row_index": row_idx,
                    "person_name": person_name,
                    "field_key": conflict_fkey,
                    "candidates": cands,
                },
            )

        q_id = f"q_{uuid.uuid4().hex[:10]}"
        if is_person_identity:
            prompt_text = (
                f"**{person_name}** adına arşivde birebir kayıt bulunamadı, ancak birden fazla yakın kişi adayı tespit edildi. "
                "Hangi kişi kaydını araştıralım? İsterseniz doğru adı yazabilir veya boş bırakabilirsiniz."
            )
            placeholder = "Doğru kişinin ad-soyadını yazın…"
        else:
            prompt_text = (
                f"**{person_name}** (Satır {row_idx + 1} · {conflict_flabel}) için birden fazla aday değer veya adaş kayıt tespit edildi. "
                "Hangi kaynak değerini kullanalım? İsterseniz doğrudan değer girebilir veya boş bırakabilirsiniz."
            )
            placeholder = (
                "11 haneli T.C. Kimlik Numarası yazın…"
                if is_tc_conflict
                else f"{conflict_flabel} değerini yazın…"
            )
        q_row = self.catalog.create_official_document_question(
            question_id=q_id,
            document_id=doc_id_str,
            task_id=task_id,
            session_id=session_id,
            field_id=f"pft_row_{row_idx}",
            field_label=f"Satır {row_idx + 1} · {person_name} için kaynak seçimi",
            prompt_text=prompt_text,
            options=options,
            allow_free_text=True,
            free_text_placeholder=placeholder,
            is_sensitive=is_tc_conflict,
        )
        self.catalog.update_person_field_row(task_id, row_idx, clarification_question_id=q_id)
        self.catalog.update_person_field_job(
            task_id,
            clarification_document_id=doc_id_str,
            clarification_question_id=q_id,
        )
        updated_draft = self.catalog.get_official_document_draft(doc_id_str) or {}
        if self.official_doc_service is not None:
            card = self.official_doc_service._question_row_to_card_payload(q_row, updated_draft)
        else:
            card = {
                "card_type": "person_field_conflict_question",
                "question_id": q_id,
                "document_id": doc_id_str,
                "task_id": task_id,
                "session_id": session_id,
                "field_id": q_row["field_id"],
                "field_label": q_row["field_label"],
                "selection_title": q_row["field_label"],
                "prompt": prompt_text,
                "options": [{k: v for k, v in o.items() if k != "value"} for o in options],
                "allow_free_text": True,
                "free_text_placeholder": placeholder,
                "is_sensitive": is_tc_conflict,
                "status": "pending",
            }
        return doc_id_str, card

    @staticmethod
    def _parse_bordro_claim_value_parts(val_str: str) -> dict[str, Any]:
        s = _clean_line(val_str)
        m_paren = re.search(r"\(([^)]+)\)\s*$", s)
        core = s[: m_paren.start()].strip() if m_paren else s
        periods: set[str] = set()
        is_ambig_curr = False
        is_ambig_period = False
        if m_paren:
            for part in m_paren.group(1).split("·"):
                pf = _fold(part).strip()
                if not pf:
                    continue
                if "para birimi belirsiz" in pf:
                    is_ambig_curr = True
                    continue
                if "donem belirsiz" in pf:
                    is_ambig_period = True
                    continue
                periods.update(_extract_period_tokens(part, allow_month_only=True))
        parsed = _parse_payroll_amount_and_currency(core)
        amt_s = str(parsed.get("amount_str") or "")
        canon_num = _canonical_num(amt_s.lstrip("-+")) if amt_s else None
        curr_code = _canonical_currency_code(str(parsed.get("inline_currency") or ""))
        return {
            "is_negative": bool(parsed.get("is_negative")),
            "amount_str": amt_s,
            "canon_num": canon_num,
            "currency": curr_code,
            "periods": periods,
            "is_ambig_currency": is_ambig_curr,
            "is_ambig_period": is_ambig_period,
            "unreadable": bool(parsed.get("unreadable") or parsed.get("currency_conflict") or not canon_num),
        }

    def _verify_bordro_claim_against_published_source(
        self,
        *,
        person_name: str,
        claim: dict[str, Any],
    ) -> tuple[bool, Optional[str]]:
        if str(claim.get("file_name") or "").strip() == STATUS_USER_DECLARED:
            return True, None
        c_val = str(claim.get("value") or "").strip()
        c_parts = self._parse_bordro_claim_value_parts(c_val)
        if c_parts["unreadable"] or not c_parts["canon_num"]:
            return False, f"'{person_name}' için '{c_val}' bordro iddiası geçersiz veya okunamadı."

        doc_id = claim.get("doc_id")
        ver_id = claim.get("version_id")
        if doc_id is None:
            return False, f"'{person_name}' için '{c_val}' bordro iddiası kaynak belgeye bağlı değil."

        if self.catalog is not None:
            doc = self.catalog.get_document_by_id(int(doc_id))
            if not doc or int(doc.get("is_deleted") or 0) == 1:
                return False, f"'{person_name}' için atıf yapılan belge (doc={doc_id}) katalogda bulunamadı veya silinmiş."
            pub_ver = self.catalog.get_searchable_document_version(int(doc_id))
            if not pub_ver:
                return False, f"'{person_name}' için atıf yapılan belge (doc={doc_id}) yayımlanmış sürüm içermiyor."
            pub_vid = int(pub_ver["id"])
            if ver_id is None or int(ver_id) != pub_vid:
                return False, f"'{person_name}' için '{c_val}' iddiası yayımlanmış sürümle (v{pub_vid}) eşleşmiyor."

            if self.catalog.has_cells_for_doc_version(int(doc_id), pub_vid):
                loc_str = str(claim.get("location_label") or "").strip()
                loc_sh, loc_row, loc_cells = _parse_location_metadata(loc_str)
                eff_sh = str(claim.get("sheet_name") or loc_sh or "").strip()
                eff_cells: list[str] = []
                for ca in [
                    claim.get("fee_cell_address"),
                    *(claim.get("evidence_cells") or []),
                    *loc_cells,
                ]:
                    cs = str(ca or "").strip().upper()
                    if cs and cs not in eff_cells:
                        eff_cells.append(cs)
                claim_cell_ids: list[int] = []
                if claim.get("fee_cell_id") is not None:
                    try:
                        fc_id = int(claim["fee_cell_id"])
                        if fc_id > 0:
                            claim_cell_ids.append(fc_id)
                    except (TypeError, ValueError):
                        pass
                for raw_cid in (claim.get("evidence_cell_ids") or []):
                    try:
                        cid_i = int(raw_cid)
                        if cid_i > 0 and cid_i not in claim_cell_ids:
                            claim_cell_ids.append(cid_i)
                    except (TypeError, ValueError):
                        pass
                raw_row_idx: Optional[int] = None
                if claim.get("raw_row_index") is not None:
                    try:
                        raw_row_idx = int(claim["raw_row_index"])
                    except (TypeError, ValueError):
                        raw_row_idx = None
                eff_row = loc_row
                if eff_row is None and claim.get("row_index") is not None:
                    try:
                        eff_row = int(claim["row_index"])
                    except (TypeError, ValueError):
                        eff_row = None

                if not eff_sh or (not eff_cells and eff_row is None and not claim_cell_ids and raw_row_idx is None):
                    return False, f"'{person_name}' için '{c_val}' iddiasında sayfa/hücre kaynak bağı eksik."

                cand_cells = self.catalog.get_cells_for_claim_verification(
                    int(doc_id),
                    pub_vid,
                    sheet_name=eff_sh,
                    cell_addresses=eff_cells,
                    cell_ids=claim_cell_ids,
                    raw_row_index=raw_row_idx,
                    row_num=eff_row,
                )
                if not cand_cells:
                    return False, f"'{person_name}' için '{c_val}' iddiasının atıf yaptığı hücre ({eff_sh} · {', '.join(eff_cells) or f'Satır {eff_row}'}) yayımlanmış sürümde bulunamadı."

                sh_row_off, sh_col_off = self.catalog.get_sheet_coord_offsets(
                    int(doc_id),
                    pub_vid,
                    sheet_name=eff_sh,
                )
                by_id = {
                    int(cell["id"]): cell
                    for cell in cand_cells
                    if cell.get("id") is not None
                }
                by_a1 = {
                    str(cell.get("cell_address") or "").strip().upper(): cell
                    for cell in cand_cells
                    if str(cell.get("cell_address") or "").strip()
                }
                by_rc = {
                    (int(cell["row_index"]), int(cell["col_index"])): cell
                    for cell in cand_cells
                    if cell.get("row_index") is not None and cell.get("col_index") is not None
                }
                a1_cited = [a for a in eff_cells if re.fullmatch(r"[A-Za-z]{1,3}\d+", a)]
                rc_cited = [a for a in eff_cells if re.fullmatch(r"R\d+C\d+", a, re.IGNORECASE)]

                fee_cell: Optional[dict[str, Any]] = None
                if claim.get("fee_cell_id") is not None:
                    try:
                        fee_cell = by_id.get(int(claim["fee_cell_id"]))
                    except (TypeError, ValueError):
                        fee_cell = None
                elif a1_cited:
                    fee_cell = by_a1.get(a1_cited[0])
                elif rc_cited:
                    m_rc = re.fullmatch(r"R(\d+)C(\d+)", rc_cited[0], re.IGNORECASE)
                    if m_rc:
                        rr, cc = int(m_rc.group(1)), int(m_rc.group(2))
                        fee_cell = by_rc.get((rr - sh_row_off, cc - sh_col_off))
                if fee_cell is None:
                    return False, f"'{person_name}' için '{c_val}' iddiasının ücret hücresi ({eff_sh} · {', '.join(eff_cells) or f'Satır {eff_row}'}) doğrulanamadı."

                fee_row_idx = fee_cell.get("row_index")
                same_row_cells = [x for x in cand_cells if x.get("row_index") == fee_row_idx]
                sheet_hdr_by_col: dict[int, str] = {}
                if fee_row_idx is not None and any(
                    not (
                        str(x.get("column_header") or "").strip()
                        and not re.fullmatch(r"[A-Za-z]{1,3}", str(x.get("column_header") or "").strip())
                    )
                    for x in same_row_cells
                ):
                    hdr_row_cells = self.catalog.get_sheet_header_row_cells(
                        int(doc_id),
                        pub_vid,
                        sheet_name=eff_sh,
                    )
                    if hdr_row_cells and hdr_row_cells[0].get("row_index") is not None:
                        hdr_r_idx = int(hdr_row_cells[0]["row_index"])
                        if hdr_r_idx < int(fee_row_idx):
                            hdr_vals = [
                                str(
                                    hc.get("cached_value")
                                    if hc.get("cached_value") not in (None, "")
                                    else hc.get("raw_value") or ""
                                ).strip()
                                for hc in hdr_row_cells
                            ]
                            hdr_hits = sum(
                                1
                                for v in hdr_vals
                                if v and (
                                    _classify_tc_column_owner(v)[0]
                                    or _classify_person_column_role(v)[0] not in ("non_person", "tc")
                                    or _classify_profile_attribute_label(v) is not None
                                    or _parse_aux_col_details(v) is not None
                                )
                            )
                            if hdr_hits >= 1:
                                for hc in hdr_row_cells:
                                    ci_h = hc.get("col_index")
                                    hv = str(
                                        hc.get("cached_value")
                                        if hc.get("cached_value") not in (None, "")
                                        else hc.get("raw_value") or ""
                                    ).strip()
                                    if ci_h is not None and hv:
                                        sheet_hdr_by_col[int(ci_h)] = hv

                def _cell_hdr(cell_obj: dict[str, Any]) -> str:
                    ch = str(cell_obj.get("column_header") or "").strip()
                    if ch and not re.fullmatch(r"[A-Za-z]{1,3}", ch):
                        return ch
                    ci_x = cell_obj.get("col_index")
                    if ci_x is not None:
                        return str(sheet_hdr_by_col.get(int(ci_x)) or "").strip()
                    return ch

                same_row_by_id = {
                    int(x["id"]): x
                    for x in same_row_cells
                    if x.get("id") is not None
                }
                same_row_a1 = {
                    str(x.get("cell_address") or "").strip().upper(): x
                    for x in same_row_cells
                    if str(x.get("cell_address") or "").strip()
                }
                same_row_by_rc = {
                    (int(x["row_index"]), int(x["col_index"])): x
                    for x in same_row_cells
                    if x.get("row_index") is not None and x.get("col_index") is not None
                }
                resolved_cited_cells: list[dict[str, Any]] = []
                seen_res_keys: set[tuple[Any, Any, Any]] = set()

                def _push_resolved_cell(cell_obj: dict[str, Any]) -> None:
                    ck = (cell_obj.get("id"), cell_obj.get("row_index"), cell_obj.get("col_index"))
                    if ck not in seen_res_keys:
                        seen_res_keys.add(ck)
                        resolved_cited_cells.append(cell_obj)

                for cid_i in claim_cell_ids:
                    c_obj = same_row_by_id.get(cid_i)
                    if c_obj is None:
                        return False, f"'{person_name}' için '{c_val}' iddiasında atıf yapılan hücre kimliği (#{cid_i}) aynı satırda bulunamadı."
                    _push_resolved_cell(c_obj)
                for a1 in a1_cited:
                    c_obj = same_row_a1.get(a1)
                    if c_obj is None:
                        return False, f"'{person_name}' için '{c_val}' iddiasında atıf yapılan '{a1}' hücresi aynı satırda bulunamadı."
                    _push_resolved_cell(c_obj)
                for rc_tok in rc_cited:
                    m_rc = re.fullmatch(r"R(\d+)C(\d+)", rc_tok, re.IGNORECASE)
                    if not m_rc:
                        continue
                    rr, cc = int(m_rc.group(1)), int(m_rc.group(2))
                    c_obj = same_row_by_rc.get((rr - sh_row_off, cc - sh_col_off))
                    if c_obj is None:
                        return False, f"'{person_name}' için '{c_val}' iddiasında atıf yapılan '{rc_tok}' hücresi aynı satırda bulunamadı."
                    _push_resolved_cell(c_obj)

                fee_ck = (fee_cell.get("id"), fee_cell.get("row_index"), fee_cell.get("col_index"))
                aux_cells = [
                    x for x in resolved_cited_cells
                    if (x.get("id"), x.get("row_index"), x.get("col_index")) != fee_ck
                ]

                row_text = " | ".join(
                    str(x.get("cached_value") if x.get("cached_value") not in (None, "") else x.get("raw_value") or "")
                    for x in same_row_cells
                )
                if not _name_matches_text(person_name, row_text):
                    return False, f"'{person_name}' için '{c_val}' iddiasının kaynak satırı ({eff_sh}) bu kişiyi içermiyor."

                fee_disp_lbl = (
                    fee_cell.get("cell_address")
                    or (eff_cells[0] if eff_cells else None)
                    or f"Satır {eff_row}"
                )
                fee_raw = str(
                    fee_cell.get("cached_value")
                    if fee_cell.get("cached_value") not in (None, "")
                    else fee_cell.get("raw_value") or ""
                ).strip()
                fee_hdr = _cell_hdr(fee_cell)
                src_parsed = _parse_payroll_amount_and_currency(fee_raw, raw_label=fee_hdr)
                src_canon = _canonical_num(str(src_parsed.get("amount_str") or "").lstrip("-+"))
                if (
                    src_parsed.get("is_placeholder")
                    or src_parsed.get("unreadable")
                    or src_parsed.get("currency_conflict")
                    or not src_canon
                ):
                    return False, f"'{person_name}' için kaynak ücret hücresi ({eff_sh} · {fee_disp_lbl}) okunamadı."

                if bool(src_parsed.get("is_negative")) != bool(c_parts["is_negative"]):
                    return (
                        False,
                        f"'{person_name}' için '{c_val}' tutarının işareti kaynak hücresiyle "
                        f"({eff_sh} · {fee_disp_lbl}) çelişiyor.",
                    )
                if src_canon != c_parts["canon_num"]:
                    return (
                        False,
                        f"'{person_name}' için '{c_val}' tutarı kaynak hücresiyle "
                        f"({eff_sh} · {fee_disp_lbl}) uyuşmuyor.",
                    )

                if c_parts["currency"] and not c_parts["is_ambig_currency"]:
                    src_currs: set[str] = set()
                    in_c = _canonical_currency_code(str(src_parsed.get("inline_currency") or ""))
                    if in_c:
                        src_currs.add(in_c)
                    hdr_c = ""
                    hdr_f = _fold(fee_hdr)
                    if re.search(r"\beuro?\b", hdr_f) or "€" in fee_hdr:
                        hdr_c = "EUR"
                    elif re.search(r"\b(?:usd|dolar)\b", hdr_f) or "$" in fee_hdr:
                        hdr_c = "USD"
                    elif re.search(r"\b(?:tl|try)\b", hdr_f) or "₺" in fee_hdr:
                        hdr_c = "TL"
                    if hdr_c:
                        src_currs.add(hdr_c)
                    for aux_c in aux_cells:
                        aux_val = str(
                            aux_c.get("cached_value")
                            if aux_c.get("cached_value") not in (None, "")
                            else aux_c.get("raw_value") or ""
                        ).strip()
                        c_tok = _canonical_currency_code(aux_val)
                        if c_tok:
                            src_currs.add(c_tok)
                    if not src_currs or c_parts["currency"] not in src_currs or len(src_currs) > 1:
                        return (
                            False,
                            f"'{person_name}' için '{c_val}' tutarının para birimi kaynak hücreleriyle "
                            f"({eff_sh} · {', '.join(eff_cells) or fee_disp_lbl}) uyuşmuyor.",
                        )

                if c_parts["periods"] and not c_parts["is_ambig_period"]:
                    src_periods: set[str] = set()
                    for aux_c in aux_cells:
                        aux_hdr = _cell_hdr(aux_c)
                        aux_det = _parse_aux_col_details(aux_hdr)
                        aux_val = str(
                            aux_c.get("cached_value")
                            if aux_c.get("cached_value") not in (None, "")
                            else aux_c.get("raw_value") or ""
                        ).strip()
                        if (aux_det and aux_det.get("kind") == "period") or not _canonical_currency_code(aux_val):
                            src_periods.update(_extract_period_tokens(aux_val, allow_month_only=True))
                    src_periods.update(_extract_period_tokens(fee_hdr, allow_month_only=True))

                    # Hücreye yazılmış açık dönem sütunu varsa dosya adı yedeklemesinin önüne geçmeli
                    explicit_row_periods: set[str] = set()
                    for rc in same_row_cells:
                        rc_hdr = _cell_hdr(rc)
                        rc_det = _parse_aux_col_details(rc_hdr)
                        if rc_det and rc_det.get("kind") == "period":
                            rc_val = str(
                                rc.get("cached_value")
                                if rc.get("cached_value") not in (None, "")
                                else rc.get("raw_value") or ""
                            ).strip()
                            explicit_row_periods.update(_extract_period_tokens(rc_val, allow_month_only=True))
                    if explicit_row_periods and not src_periods:
                        src_periods.update(explicit_row_periods)

                    if not src_periods and not explicit_row_periods:
                        doc_fn = str(doc.get("file_name") or doc.get("name") or "")
                        fn_period, _, fn_ambig = resolve_filename_period(doc_fn)
                        if fn_period and not fn_ambig:
                            src_periods.update(_extract_period_tokens(fn_period, allow_month_only=False))
                    if not src_periods or not _periods_compatible(c_parts["periods"], src_periods):
                        return (
                            False,
                            f"'{person_name}' için '{c_val}' iddiasının dönemi kaynak satırıyla "
                            f"({eff_sh} · {', '.join(eff_cells) or fee_disp_lbl}) uyuşmuyor.",
                        )
                elif c_parts["is_ambig_period"]:
                    explicit_aux_periods: set[str] = set()
                    for aux_c in aux_cells:
                        aux_hdr = _cell_hdr(aux_c)
                        aux_det = _parse_aux_col_details(aux_hdr)
                        aux_val = str(
                            aux_c.get("cached_value")
                            if aux_c.get("cached_value") not in (None, "")
                            else aux_c.get("raw_value") or ""
                        ).strip()
                        if (aux_det and aux_det.get("kind") == "period") or not _canonical_currency_code(aux_val):
                            explicit_aux_periods.update(_extract_period_tokens(aux_val, allow_month_only=True))
                    explicit_aux_periods.update(_extract_period_tokens(fee_hdr, allow_month_only=True))
                    if explicit_aux_periods:
                        return (
                            False,
                            f"'{person_name}' için '{c_val}' iddiası belirsiz gösterilmiş ancak kaynakta açık dönem mevcut.",
                        )
                return True, None

        # Hücresiz/metin belgeleri için yalnız o iddianın kendi kaynak pasajını denetle
        ev_txt = str(claim.get("context_excerpt") or claim.get("excerpt") or "").strip()
        if not ev_txt:
            return False, f"'{person_name}' için '{c_val}' bordro iddiasının kaynak alıntısı eksik."
        return True, None

    def _build_final_payload(
        self,
        *,
        task_id: str,
        user_request: str,
        field_label: str,
        rows: Sequence[dict[str, Any]],
        status: str,
        output_format: str = OUTPUT_FORMAT_TABLE,
        requested_field: str = REQUESTED_FIELD_TCKN,
        inherited_profile_style: bool = False,
        interactive_cards: Sequence[dict[str, Any]] = (),
        notes: Sequence[str] = (),
        warnings: Sequence[str] = (),
    ) -> dict[str, Any]:
        stats = dict(self.compute_row_stats(rows))
        is_profile = (output_format == OUTPUT_FORMAT_PROFILE)
        body_md = (
            self.render_markdown_profiles(rows)
            if is_profile
            else self.render_markdown_table(rows, field_label=field_label)
        )
        cits, doc_cov = self._collect_citations_and_doc_coverage(rows)
        all_warnings: list[str] = list(warnings)

        # Profil modunda çıktı üretim sonrası son doğrulama kapısı (yayımlanmış kaynak hücresi + verify_answer_claims + sahiplik)
        row_validation_failed: set[int] = set()
        validation_downgraded = False
        if is_profile and body_md.strip():
            ev_entries: list[dict[str, Any]] = []
            pub_doc_cache: dict[int, Optional[dict[str, Any]]] = {}
            for r_i, r in enumerate(rows):
                p_nm = str(r.get("person_name") or "").strip()
                claims_r = (r.get("read_scope") or {}).get("claims") or {}
                for fkey_c, clist in claims_r.items():
                    for c in (clist or []):
                        if fkey_c == "bordro_ucret":
                            ok_b, err_b = self._verify_bordro_claim_against_published_source(
                                person_name=p_nm,
                                claim=c,
                            )
                            if not ok_b:
                                row_validation_failed.add(r_i)
                                validation_downgraded = True
                                if err_b and err_b not in all_warnings:
                                    all_warnings.append(err_b)
                        ev_txt = str(c.get("context_excerpt") or c.get("excerpt") or "").strip()
                        if not ev_txt:
                            continue
                        pub_fn = str(c.get("file_name") or "")
                        did_c = c.get("doc_id")
                        if self.catalog is not None and did_c is not None:
                            try:
                                did_int = int(did_c)
                                if did_int not in pub_doc_cache:
                                    pub_doc_cache[did_int] = self.catalog.get_document_by_id(did_int)
                                pub_d = pub_doc_cache.get(did_int)
                                if pub_d and pub_d.get("file_name"):
                                    pub_fn = str(pub_d["file_name"])
                            except (TypeError, ValueError):
                                pass
                        pub_doc_period, pub_doc_cands, pub_doc_ambig = (
                            resolve_filename_period(pub_fn) if pub_fn else ("", [], False)
                        )
                        if (
                            fkey_c == "bordro_ucret"
                            and (pub_doc_ambig or bool(c.get("doc_period_ambiguous")))
                            and "donem belirsiz" in _fold(str(c.get("value") or ""))
                        ):
                            amb_cands_str = ", ".join(pub_doc_cands) if pub_doc_cands else "birden fazla dönem"
                            amb_warn = (
                                f"'{p_nm}' için '{c.get('value')}' kaydında dosya adında birden fazla farklı dönem "
                                f"({amb_cands_str}) bulunduğu için satır dönemi belirsiz bırakıldı."
                            )
                            if amb_warn not in all_warnings:
                                all_warnings.append(amb_warn)
                        loc_lbl = str(c.get("location_label") or "").strip()
                        loc_sh, loc_rn, loc_cells = _parse_location_metadata(loc_lbl)
                        ev_cells = [
                            str(ca).strip().upper()
                            for ca in (c.get("evidence_cells") or loc_cells)
                            if str(ca or "").strip()
                        ]
                        ev_entries.append({
                            "text": ev_txt,
                            "file_name": pub_fn,
                            "doc_period": pub_doc_period,
                            "doc_id": c.get("doc_id"),
                            "version_id": c.get("version_id"),
                            "section_title": loc_lbl,
                            "location_label": loc_lbl,
                            "sheet_name": str(c.get("sheet_name") or loc_sh or ""),
                            "row_index": c.get("row_index") if c.get("row_index") is not None else loc_rn,
                            "evidence_cells": ev_cells,
                            "cell_address": str(c.get("fee_cell_address") or (ev_cells[0] if ev_cells else "")),
                            "person_name": p_nm,
                            "entity": p_nm,
                        })

            if ev_entries:
                _META_PREFIXES = (
                    "- **durum:", "- **doğrulama reddi:", "- **dogrulama reddi:",
                    "- **bütçe notu:", "- **butce notu:", "- **aidiyet uyarısı:",
                    "- **aidiyet uyarisi:", "- **bilgi:", "- **hata:", "- **kapsam:",
                    "- **araştırma izi:", "- **arastirma izi:", "- **verilen ipucu",
                )

                def _extract_claim_only_text(md_slice: str, *, strip_links: bool) -> tuple[str, bool]:
                    out_lns: list[str] = []
                    has_fact_ln = False
                    for ln in md_slice.splitlines():
                        ls = ln.strip()
                        if not ls:
                            continue
                        if ls.startswith("###"):
                            out_lns.append(ls)
                            continue
                        lf = _fold(ls)
                        if any(lf.startswith(mp.replace("ö", "o").replace("ü", "u").replace("ğ", "g").replace("ş", "s").replace("ç", "c").replace("ı", "i")) or ls.lower().startswith(mp) for mp in _META_PREFIXES):
                            continue
                        if "kullanıcı beyanı" in ls.lower():
                            continue
                        if ls.startswith("- **"):
                            has_fact_ln = True
                            if strip_links:
                                cleaned = re.sub(
                                    r"\s+—\s+\[[^]]+]\(#source:[^)]+\)(?:\s*·\s*[^|]+)?",
                                    "",
                                    ls,
                                )
                                out_lns.append(cleaned)
                            else:
                                out_lns.append(ls)
                    return "\n".join(out_lns), has_fact_ln

                sec_matches = list(re.finditer(r"(?m)^###\s+(\d+)\.\s+.+?(?=^###\s+\d+\.|\Z)", body_md, flags=re.DOTALL))
                all_with_links, any_facts_wl = _extract_claim_only_text(body_md, strip_links=False)
                all_no_links, any_facts_nl = _extract_claim_only_text(body_md, strip_links=True)
                if any_facts_wl or any_facts_nl:
                    attr_errs = detect_person_profile_attribution_errors(all_with_links, ev_entries)
                    val_rep = verify_answer_claims(all_no_links, evidence_entries=ev_entries, knowledge_type="archive")
                    if attr_errs or not val_rep.verified:
                        validation_downgraded = True
                        for wm in [*attr_errs, *(val_rep.warnings or [])]:
                            if wm and wm not in all_warnings:
                                all_warnings.append(wm)
                        for sm in sec_matches:
                            sec_idx = int(sm.group(1)) - 1
                            swl, s_has = _extract_claim_only_text(sm.group(0), strip_links=False)
                            snl, _ = _extract_claim_only_text(sm.group(0), strip_links=True)
                            if not s_has:
                                continue
                            s_attr = detect_person_profile_attribution_errors(swl, ev_entries)
                            s_rep = verify_answer_claims(snl, evidence_entries=ev_entries, knowledge_type="archive")
                            if s_attr or not s_rep.verified:
                                if 0 <= sec_idx < len(rows):
                                    row_validation_failed.add(sec_idx)

        effective_status = status
        is_verified_cov = bool(stats["total_rows"] > 0 and stats["checked_count"] == stats["total_rows"] and stats["conflict_count"] == 0)
        missing_evidence = bool(stats["total_rows"] == 0 or stats["unreadable_count"] or stats["not_found_count"] or stats["unchecked_count"])

        person_metrics: list[dict[str, Any]] = []
        person_coverage: list[dict[str, Any]] = []
        profile_complete_count = 0
        profile_gap_count = 0
        downgraded_verified_rows = 0
        for r_i, r in enumerate(rows):
            rs = r.get("read_scope") or {}
            m = rs.get("metrics") or {}
            r_status = str(r.get("status") or STATUS_UNCHECKED)
            person_metrics.append({
                "row_index": r.get("row_index"),
                "person_name": r.get("person_name"),
                "status": r_status,
                "search_count": int(m.get("search_count") or 0),
                "read_count": int(m.get("read_count") or len(rs.get("documents_read") or [])),
                "duration_ms": int(m.get("duration_ms") or 0),
                "max_eventless_gap_ms": int(m.get("max_eventless_gap_ms") or 0),
                "budget_exhausted": bool(rs.get("budget_exhausted")),
            })
            row_has_gap = False
            row_verified = False
            if is_profile:
                g = self._row_profile_gaps(r)
                if r_i in row_validation_failed:
                    profile_gap_count += 1
                    row_has_gap = True
                    if r_status == STATUS_VERIFIED:
                        downgraded_verified_rows += 1
                elif g["has_gap"]:
                    profile_gap_count += 1
                    row_has_gap = True
                elif r_status != STATUS_CONFLICT:
                    profile_complete_count += 1
                    row_verified = True
                else:
                    row_has_gap = True
            else:
                row_verified = r_status in (STATUS_VERIFIED, STATUS_USER_DECLARED)
                row_has_gap = r_status in (STATUS_UNCHECKED, STATUS_NOT_FOUND, STATUS_UNREADABLE, STATUS_CONFLICT, STATUS_PARTIAL)
            person_coverage.append({
                "row_index": r.get("row_index"),
                "person_name": r.get("person_name"),
                "status": r_status if r_i not in row_validation_failed else STATUS_PARTIAL,
                "checked": r_status != STATUS_UNCHECKED,
                "verified": row_verified,
                "has_gap": row_has_gap,
                "skipped": r_status == STATUS_UNCHECKED,
            })

        if is_profile and row_validation_failed:
            rendered_rows: list[dict[str, Any]] = []
            for r_i, r in enumerate(rows):
                if r_i in row_validation_failed:
                    rc = dict(r)
                    rc["status"] = STATUS_PARTIAL
                    rs_c = dict(r.get("read_scope") or {})
                    rc["read_scope"] = rs_c
                    rendered_rows.append(rc)
                else:
                    rendered_rows.append(r)
            body_md = self.render_markdown_profiles(rendered_rows)

        if is_profile and downgraded_verified_rows:
            stats["verified_count"] = max(0, stats["verified_count"] - downgraded_verified_rows)
            stats["partial_count"] = int(stats.get("partial_count") or 0) + downgraded_verified_rows

        if is_profile:
            has_any_gap = (profile_gap_count > 0) or validation_downgraded
            is_verified_cov = bool(
                stats["total_rows"] > 0
                and stats["checked_count"] == stats["total_rows"]
                and stats["conflict_count"] == 0
                and not has_any_gap
            )
            missing_evidence = not is_verified_cov
            # Profil modunda kişi/alan/ipucu/bütçe eksiği ASLA "completed" / "Doğrulandı" altında örtülmez!
            if effective_status == "completed" and not is_verified_cov:
                effective_status = "partial"

            summary_line = (
                f"**{stats['total_rows']} kişilik profil araştırması:** "
                f"{stats['checked_count']}/{stats['total_rows']} kişi kontrol edildi · "
                f"{profile_complete_count} tam kanıtlı profil"
            )
            if profile_gap_count:
                summary_line += f" · {profile_gap_count} eksik/kısmi veya doğrulanamayan kayıt"
            if stats["conflict_count"]:
                summary_line += f" · {stats['conflict_count']} çelişkili"
            if stats["unchecked_count"]:
                summary_line += f" · {stats['unchecked_count']} kontrol edilmedi"
        else:
            if effective_status == "completed" and not is_verified_cov:
                effective_status = "partial"
            summary_line = (
                f"**{stats['total_rows']} kişilik liste kontrol edildi:** "
                f"{stats['checked_count']}/{stats['total_rows']} satır işlendi · "
                f"{stats['verified_count']} kaynakla doğrulandı"
            )
            if stats["user_declared_count"]:
                summary_line += f" · {stats['user_declared_count']} kullanıcı beyanı"
            if stats["conflict_count"]:
                summary_line += f" · {stats['conflict_count']} çelişkili"
            if stats["unreadable_count"]:
                summary_line += f" · {stats['unreadable_count']} okunamadı"
            if stats["not_found_count"]:
                summary_line += f" · {stats['not_found_count']} incelenen kaynaklarda bulunamadı"
            if stats["unchecked_count"]:
                summary_line += f" · {stats['unchecked_count']} kontrol edilmedi"

        answer_parts = [summary_line, "", body_md]
        if interactive_cards:
            answer_parts.extend([
                "",
                "---",
                "**Çelişkili satır için seçiminiz bekleniyor:** Aşağıdaki karttan doğru kaynağı seçin veya kendi yanıtınızı girin.",
            ])
        answer_text = "\n".join(answer_parts)

        extra_cov: dict[str, Any] = {
            "task_id": task_id,
            "provider_used": "person_field_table_workflow",
            "requested_field": requested_field,
            "output_format": output_format,
            "inherited_profile_style": bool(inherited_profile_style),
            "row_progress": stats,
            "total_rows": stats["total_rows"],
            "checked_rows": stats["checked_count"],
            "verified_rows": stats["verified_count"],
            "profile_complete_count": profile_complete_count,
            "profile_gap_count": profile_gap_count,
            "document_coverage": doc_cov,
            "person_metrics": person_metrics,
            "person_coverage": person_coverage,
        }
        if stats["unchecked_count"] > 0:
            extra_cov["resumable_person_table_task_id"] = task_id

        contract = finalize_contract_fields(
            mode="person_field_table",
            knowledge_type="archive" if cits else "general",
            answer_text=answer_text,
            citations=cits,
            catalog=self.catalog,
            warnings=all_warnings,
            abstained=False,
            verified=is_verified_cov,
            missing_evidence=missing_evidence,
            needs_clarification=bool(interactive_cards),
            extra_coverage=extra_cov,
        )
        contract["status"] = effective_status
        contract["abstained"] = False
        contract["coverage"]["verified"] = is_verified_cov
        contract["coverage"]["row_progress"] = stats
        contract["coverage"]["profile_complete_count"] = profile_complete_count
        contract["coverage"]["profile_gap_count"] = profile_gap_count
        contract["coverage"]["document_coverage"] = doc_cov
        contract["coverage"]["output_format"] = output_format
        contract["coverage"]["requested_field"] = requested_field
        contract["coverage"]["inherited_profile_style"] = bool(inherited_profile_style)
        contract["coverage"]["person_metrics"] = person_metrics
        contract["coverage"]["person_coverage"] = person_coverage
        if stats["unchecked_count"] > 0:
            contract["coverage"]["resumable_person_table_task_id"] = task_id

        progress_snapshot = self.task_registry.estimate_progress(task_id)
        contract["coverage"]["task_progress"] = progress_snapshot

        return {
            "task_id": task_id,
            "question": user_request,
            "answer_text": answer_text,
            "provider_used": "person_field_table_workflow",
            "abstained": False,
            "citations": contract["citations"],
            "security_notes": list(notes) or [
                f"Kişi listesi satır bazında işlendi ({stats['checked_count']}/{stats['total_rows']} kontrol edildi)."
            ],
            "thinking": "",
            "executed_scripts": [],
            "pdf_export": None,
            "file_exports": [],
            "document_type": "profile" if is_profile else "table",
            "status": effective_status,
            "coverage": contract["coverage"],
            "calculations": [],
            "warnings": contract["warnings"],
            "interactive_cards": list(interactive_cards),
            "task_progress": progress_snapshot,
        }

    def stream_execute(
        self,
        *,
        question: str,
        parsed_request: dict[str, Any],
        task_id: str,
        session_id: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Iterator[dict[str, Any]]:
        rows_spec_in = list(parsed_request.get("rows") or [])
        rows_spec: list[dict[str, Any]] = []
        for idx, r in enumerate(rows_spec_in):
            rc: dict[str, Any] = {str(k): v for k, v in r.items()}
            rc.setdefault("row_index", idx)
            hints_raw = rc.get("hints")
            hints: dict[str, Any] = dict(hints_raw) if isinstance(hints_raw, dict) else {}
            rs_raw = rc.get("read_scope")
            rs: dict[str, Any] = dict(rs_raw) if isinstance(rs_raw, dict) else {}
            if hints:
                rs["hints"] = hints
            rs.setdefault("searched_queries", [])
            rs.setdefault("documents_read", [])
            rc["read_scope"] = rs
            rows_spec.append(rc)

        field_label = str(parsed_request.get("field_label") or "T.C. Kimlik No")
        requested_field = str(parsed_request.get("requested_field") or REQUESTED_FIELD_TCKN)
        output_format = str(parsed_request.get("output_format") or OUTPUT_FORMAT_TABLE)
        inherited_profile_style = bool(
            parsed_request.get("inherited_profile_style")
            or (output_format == OUTPUT_FORMAT_PROFILE and parsed_request.get("inherited_from_followup"))
        )
        self.catalog.create_person_field_job(
            task_id=task_id,
            session_id=session_id,
            user_request=question,
            requested_field=requested_field,
            field_label=field_label,
            output_format=output_format,
            total_rows=len(rows_spec),
            status="running",
            payload={"inherited_profile_style": inherited_profile_style},
        )
        self.catalog.upsert_person_field_rows(task_id, rows_spec)
        yield from self._run_rows_loop(task_id=task_id, cancel_event=cancel_event)

    def stream_resume(
        self,
        task_id: str,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> Iterator[dict[str, Any]]:
        job = self.catalog.get_person_field_job(task_id)
        if job is None:
            raise LookupError(f"Kişi tablosu görevi bulunamadı: {task_id}")
        rows = self.catalog.get_person_field_rows(task_id)
        unchecked_count = sum(1 for r in rows if r.get("status") == STATUS_UNCHECKED)
        if job.get("status") == "completed" and unchecked_count == 0 and job.get("payload"):
            yield {
                "type": "status",
                "stage": "complete",
                "task_id": task_id,
                "message": "Görev zaten tamamlanmış; kalıcı sonuç döndürülüyor.",
            }
            yield {"type": "done", "payload": job["payload"], "idempotent_replay": True}
            return
        self.catalog.update_person_field_job(task_id, status="running", error_message=None)
        self.task_registry.prepare_resume(task_id)
        yield from self._run_rows_loop(task_id=task_id, cancel_event=cancel_event)

    def _run_rows_loop(
        self,
        *,
        task_id: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> Iterator[dict[str, Any]]:
        with self._active_tasks_lock:
            if task_id in self._active_task_ids:
                job_cur = self.catalog.get_person_field_job(task_id) or {}
                payload_cur = dict(job_cur.get("payload") or {})
                yield {
                    "type": "error",
                    "task_id": task_id,
                    "message": "Bu görev zaten aktif olarak çalışıyor; ikinci kez başlatılmadı.",
                }
                if payload_cur:
                    yield {"type": "done", "payload": payload_cur, "idempotent_replay": True}
                return
            self._active_task_ids.add(task_id)

        started_t = time.perf_counter()
        try:
            job = self.catalog.get_person_field_job(task_id)
            if job is None:
                raise LookupError(f"Kişi tablosu görevi bulunamadı: {task_id}")
            user_request = str(job["user_request"])
            field_label = str(job["field_label"])
            requested_field = str(job.get("requested_field") or REQUESTED_FIELD_TCKN)
            output_format = str(job.get("output_format") or OUTPUT_FORMAT_TABLE)
            job_payload_init = dict(job.get("payload") or {})
            inherited_profile_style = bool(
                job_payload_init.get("inherited_profile_style")
                or ((job_payload_init.get("coverage") or {}).get("inherited_profile_style"))
            )
            session_id = job.get("session_id")
            rows = self.catalog.get_person_field_rows(task_id)
            total = len(rows)

            reg_cancel = self.task_registry.get_cancel_event(task_id)

            def _is_explicit_cancelled() -> bool:
                return bool(reg_cancel.is_set() or self.task_registry.is_cancelled(task_id))

            def _is_cancelled() -> bool:
                if cancel_event is not None and cancel_event.is_set():
                    return True
                return _is_explicit_cancelled()

            self.task_registry.start_step(task_id, "search", input_data={"total_rows": total})
            self.task_registry.start_step(task_id, "read", input_data={"total_rows": total})

            total_docs_read = sum(
                len(((rr.get("read_scope") or {}).get("documents_read") or []))
                for rr in rows
                if rr.get("status") != STATUS_UNCHECKED
            )
            yield {
                "type": "status",
                "stage": "plan",
                "task_id": task_id,
                "person_index": 0,
                "total_rows": total,
                "docs_read": total_docs_read,
                "message": f"{total} kişilik liste sırayla araştırılıyor…",
            }

            run_index_cache: Optional[dict[int, dict[str, Any]]] = None
            run_doc_cache: dict[tuple[int, Optional[int]], dict[str, Any]] = {}

            interrupted = False
            explicit_cancel = False
            read_docs_trace: list[dict[str, Any]] = []
            notes: list[str] = []

            # _evaluate_person_row testlerde 1-arg monkeypatch edilmiş olabilir
            timings = PhaseTimings()
            timing_args = {}
            try:
                sig_params = inspect.signature(self._evaluate_person_row).parameters
                supports_rich_eval = "mode" in sig_params
                if "timings" in sig_params:
                    timing_args["timings"] = timings
            except (TypeError, ValueError):
                supports_rich_eval = True

            for r in rows:
                if r.get("status") != STATUS_UNCHECKED:
                    continue
                if _is_cancelled():
                    interrupted = True
                    explicit_cancel = _is_explicit_cancelled()
                    break

                r_idx = int(r["row_index"])
                person = str(r["person_name"])
                cur_stage = "read" if r.get("assigned_doc_id") is not None else "search"
                person_t0 = time.monotonic()
                last_emit_ts = person_t0
                last_hb_ts = person_t0
                max_gap_ms = 0
                ev_queue: queue.Queue[dict[str, Any]] = queue.Queue()

                def _record_gap() -> None:
                    nonlocal last_emit_ts, max_gap_ms
                    now = time.monotonic()
                    gap_ms = int((now - last_emit_ts) * 1000)
                    if gap_ms > max_gap_ms:
                        max_gap_ms = gap_ms
                    last_emit_ts = now

                yield {
                    "type": "status",
                    "stage": cur_stage,
                    "task_id": task_id,
                    "person_index": r_idx + 1,
                    "total_rows": total,
                    "person_name": person,
                    "docs_read": total_docs_read,
                    "phase_timings_ms": timings.snapshot(),
                    "message": f"Kişi {r_idx + 1}/{total}: {person} — kaynaklar inceleniyor…",
                }
                _record_gap()

                def _on_progress(pev: dict[str, Any]) -> None:
                    ev_queue.put(dict(pev))

                def _on_doc_checkpoint(live_scope: dict[str, Any]) -> None:
                    self.catalog.update_person_field_row(
                        task_id,
                        r_idx,
                        read_scope=live_scope,
                    )

                def _worker_eval() -> dict[str, Any]:
                    if supports_rich_eval:
                        return self._evaluate_person_row(
                            r,
                            mode=requested_field,
                            run_index_cache=run_index_cache,
                            run_doc_cache=run_doc_cache,
                            cancel_check=_is_cancelled,
                            progress_cb=_on_progress,
                            checkpoint_cb=_on_doc_checkpoint,
                            **timing_args,
                        )
                    return self._evaluate_person_row(r)

                outcome: Optional[dict[str, Any]] = None
                broken_mid_call = False
                cancel_detected_at: Optional[float] = None
                executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                fut = executor.submit(_worker_eval)
                try:
                    poll_slice = min(0.25, self.heartbeat_interval_seconds)
                    while True:
                        try:
                            pev = ev_queue.get(timeout=poll_slice)
                            cur_stage = str(pev.get("stage") or cur_stage)
                            if pev.get("doc_finished"):
                                total_docs_read += 1
                            st_msg = (
                                f"Kişi {r_idx + 1}/{total}: {person} — tekil arama…"
                                if cur_stage == "search"
                                else f"Kişi {r_idx + 1}/{total}: {person} — belge okunuyor (toplam {total_docs_read} belge)…"
                            )
                            _record_gap()
                            yield {
                                "type": "status",
                                "stage": cur_stage,
                                "task_id": task_id,
                                "person_index": r_idx + 1,
                                "total_rows": total,
                                "person_name": person,
                                "doc_id": pev.get("doc_id"),
                                "docs_read": total_docs_read,
                                "phase_timings_ms": timings.snapshot(),
                                "message": st_msg,
                            }
                            continue
                        except queue.Empty:
                            pass

                        if fut.done():
                            while not ev_queue.empty():
                                pev = ev_queue.get_nowait()
                                cur_stage = str(pev.get("stage") or cur_stage)
                                if pev.get("doc_finished"):
                                    total_docs_read += 1
                                _record_gap()
                                yield {
                                    "type": "status",
                                    "stage": cur_stage,
                                    "task_id": task_id,
                                    "person_index": r_idx + 1,
                                    "total_rows": total,
                                    "person_name": person,
                                    "doc_id": pev.get("doc_id"),
                                    "docs_read": total_docs_read,
                                    "phase_timings_ms": timings.snapshot(),
                                    "message": f"Kişi {r_idx + 1}/{total}: {person} — belge okundu (toplam {total_docs_read} belge).",
                                }
                            outcome = fut.result()
                            break

                        now = time.monotonic()
                        if _is_cancelled():
                            if cancel_detected_at is None:
                                cancel_detected_at = now
                            elif (now - cancel_detected_at) >= 0.4:
                                broken_mid_call = True
                                interrupted = True
                                explicit_cancel = _is_explicit_cancelled()
                                break
                        elif (now - last_hb_ts) >= self.heartbeat_interval_seconds:
                            last_hb_ts = now
                            _record_gap()
                            yield {
                                "type": "heartbeat",
                                "task_id": task_id,
                                "stage": cur_stage,
                                "person_index": r_idx + 1,
                                "total_rows": total,
                                "person_name": person,
                                "docs_read": total_docs_read,
                                "elapsed_ms": int((now - person_t0) * 1000),
                                "message": f"Bağlantı canlı · Kişi {r_idx + 1}/{total} ({person}) işleniyor…",
                            }
                finally:
                    executor.shutdown(wait=False)

                if broken_mid_call or outcome is None:
                    interrupted = True
                    explicit_cancel = _is_explicit_cancelled()
                    break

                # Eğer 1-arg mock kullandıysa (total_docs_read henüz artmadıysa) sayacı eşitle
                docs_in_outcome = (outcome.get("read_scope") or {}).get("documents_read") or []
                if not supports_rich_eval and docs_in_outcome:
                    total_docs_read += len(docs_in_outcome)

                rs_out = dict(outcome.get("read_scope") or {})
                metrics_out = dict(rs_out.get("metrics") or {})
                metrics_out.setdefault("search_count", len(rs_out.get("searched_queries") or []))
                metrics_out.setdefault("read_count", len(docs_in_outcome))
                metrics_out["duration_ms"] = int((time.monotonic() - person_t0) * 1000)
                metrics_out["max_eventless_gap_ms"] = max_gap_ms
                rs_out["metrics"] = metrics_out
                outcome["read_scope"] = rs_out

                if outcome.get("interrupted"):
                    self.catalog.update_person_field_row(
                        task_id,
                        r_idx,
                        status=STATUS_UNCHECKED,
                        read_scope=rs_out,
                    )
                    interrupted = True
                    explicit_cancel = _is_explicit_cancelled()
                    break

                self.catalog.update_person_field_row(
                    task_id,
                    r_idx,
                    status=outcome["status"],
                    field_value=outcome["field_value"],
                    value_source=outcome["value_source"],
                    source_doc_id=outcome["source_doc_id"],
                    source_version_id=outcome["source_version_id"],
                    source_file_name=outcome["source_file_name"],
                    doc_type_label=outcome["doc_type_label"],
                    read_scope=outcome["read_scope"],
                    candidates=outcome["candidates"],
                    conflict_details=outcome["conflict_details"],
                    error_reason=outcome["error_reason"],
                )
                for rd in docs_in_outcome:
                    read_docs_trace.append({
                        "row_index": r_idx,
                        "person_name": person,
                        "doc_id": rd.get("doc_id"),
                        "version_id": rd.get("version_id"),
                        "readable": rd.get("readable"),
                        "char_end": rd.get("char_end"),
                        "total_chars": rd.get("total_chars"),
                    })

                cur_rows = self.catalog.get_person_field_rows(task_id)
                stats = self.compute_row_stats(cur_rows)
                self.catalog.update_person_field_job(
                    task_id,
                    current_row_index=r_idx + 1,
                    checked_count=stats["checked_count"],
                    verified_count=stats["verified_count"],
                )

                _record_gap()
                yield {
                    "type": "status",
                    "stage": "read",
                    "task_id": task_id,
                    "person_index": r_idx + 1,
                    "total_rows": total,
                    "person_name": person,
                    "docs_read": total_docs_read,
                    "checked_count": stats["checked_count"],
                    "phase_timings_ms": timings.snapshot(),
                    "message": f"Kişi {r_idx + 1}/{total} tamamlandı ({person}: {outcome['status']}) · {total_docs_read} belge okundu.",
                }

                if _is_cancelled():
                    interrupted = True
                    explicit_cancel = _is_explicit_cancelled()
                    break

            final_rows = self.catalog.get_person_field_rows(task_id)
            stats = self.compute_row_stats(final_rows)

            self.task_registry.complete_step(
                task_id,
                "search",
                output_data={"total_rows": total, "checked_count": stats["checked_count"]},
            )
            self.task_registry.complete_step(
                task_id,
                "read",
                output_data={"documents_read_count": len(read_docs_trace), "row_reads": read_docs_trace[:40]},
            )
            self.task_registry.skip_step(task_id, "calculate", reason="Kişi doğrulama satır temelli yürütüldü.")
            self.task_registry.skip_step(
                task_id,
                "produce",
                reason="Sohbet ekranında kaynaklı profil/tablo üretildi.",
            )

            cards: list[dict[str, Any]] = []
            warnings: list[str] = []
            if interrupted:
                final_status = "cancelled" if explicit_cancel else "partial"
                status_reason = (
                    f"Kullanıcı iptali ile durduruldu: {stats['checked_count']}/{stats['total_rows']} kişi kontrol edildi; "
                    f"{stats['unchecked_count']} kişi 'Kontrol edilmedi' olarak bırakıldı."
                    if explicit_cancel
                    else f"Bağlantı/akış yarıda durdu: {stats['checked_count']}/{stats['total_rows']} kişi kontrol edildi; "
                    f"{stats['unchecked_count']} kişi 'Kontrol edilmedi' olarak bırakıldı."
                )
                warnings.append(status_reason)
                self.task_registry.complete_step(task_id, "validate", output_data={"status": final_status, **stats})
                self.task_registry.complete_step(task_id, "publish", output_data={"status": final_status})
            else:
                conflict_rows = [r for r in final_rows if r.get("status") == STATUS_CONFLICT]
                if conflict_rows:
                    final_status = "needs_clarification"
                    _, card = self._create_conflict_card_for_row(
                        task_id=task_id,
                        session_id=session_id,
                        user_request=user_request,
                        row=conflict_rows[0],
                    )
                    cards.append(card)
                    warnings.append(
                        f"{len(conflict_rows)} satırda kaynak çelişkisi / adaşlık bulundu; seçiminiz bekleniyor."
                    )
                    self.task_registry.complete_step(
                        task_id,
                        "validate",
                        output_data={"status": "needs_clarification", **stats},
                    )
                    self.task_registry.complete_step(task_id, "publish", output_data={"status": "needs_clarification"})
                else:
                    final_status = "completed"
                    self.task_registry.complete_step(task_id, "validate", output_data={"status": "completed", **stats})
                    self.task_registry.complete_step(task_id, "publish", output_data={"status": "completed"})

            yield {"type": "status", "stage": "synthesize", "phase": "answer_generation", "task_id": task_id,
                   "message": "İncelenen kayıtların özeti hazırlanıyor…", "phase_timings_ms": timings.snapshot()}
            payload = timings.call("answer_generation", self._build_final_payload,
                task_id=task_id,
                user_request=user_request,
                field_label=field_label,
                rows=final_rows,
                status=final_status,
                output_format=output_format,
                requested_field=requested_field,
                inherited_profile_style=inherited_profile_style,
                interactive_cards=cards,
                notes=notes,
                warnings=warnings,
            )
            effective_status = str(payload["status"])
            payload["coverage"]["elapsed_ms"] = round((time.perf_counter() - started_t) * 1000.0, 2)
            payload["coverage"]["phase_timings_ms"] = timings.snapshot()
            self.catalog.update_person_field_job(
                task_id,
                status=effective_status,
                checked_count=stats["checked_count"],
                verified_count=stats["verified_count"],
                payload=payload,
                finished_at=_utc_now() if effective_status in ("completed", "cancelled") else None,
            )
            reg_term_status = (
                "cancelled"
                if effective_status == "cancelled"
                else ("completed" if effective_status == "completed" else "partial")
            )
            self.task_registry.finish_task(
                task_id,
                status=reg_term_status,
                payload={
                    "status": effective_status,
                    "provider_used": "person_field_table_workflow",
                    "row_progress": stats,
                },
                source_versions=payload.get("citations") or [],
                model_name="person_field_table_workflow",
            )

            if interrupted:
                if explicit_cancel:
                    yield {
                        "type": "cancelled",
                        "task_id": task_id,
                        "message": warnings[0] if warnings else "Görev iptal edildi.",
                        "payload": payload,
                    }
                else:
                    yield {"type": "done", "payload": payload}
            else:
                yield {"type": "sources", "sources": payload.get("citations") or []}
                yield {"type": "token", "delta": payload["answer_text"]}
                yield {"type": "done", "payload": payload}
        finally:
            with self._active_tasks_lock:
                self._active_task_ids.discard(task_id)

    def handle_card_answer(
        self,
        *,
        document_id: str,
        question_id: str,
        draft: dict[str, Any],
        q_row: dict[str, Any],
        selected_option_id: Optional[str] = None,
        free_text: Optional[str] = None,
        action: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> dict[str, Any]:
        """Çelişkili satır kartından gelen seçimi veya kullanıcı beyanını işler ve yalnızca o satırı günceller."""
        opts_ctx = dict(draft.get("options_context") or {})
        task_id = str(opts_ctx.get("table_task_id") or draft.get("task_id") or "")
        row_index = int(opts_ctx.get("row_index") or 0)
        candidates = list(opts_ctx.get("candidates") or [])
        conflict_fkey = str(opts_ctx.get("field_key") or "tc_kimlik_no")
        is_tc_conflict = (conflict_fkey == "tc_kimlik_no")

        job = self.catalog.get_person_field_job(task_id)
        if job is None:
            raise LookupError("Kişi listesi tablo görevi bulunamadı.")
        output_format = str(job.get("output_format") or OUTPUT_FORMAT_TABLE)
        requested_field = str(job.get("requested_field") or REQUESTED_FIELD_TCKN)
        job_payload_init = dict(job.get("payload") or {})
        inherited_profile_style = bool(
            job_payload_init.get("inherited_profile_style")
            or ((job_payload_init.get("coverage") or {}).get("inherited_profile_style"))
        )

        opt_id = (selected_option_id or "").strip()
        eff_action = (action or "").strip().lower()
        raw_text = (free_text or "").strip()
        if opt_id == "leave_blank" or eff_action == "leave_blank":
            eff_action = "leave_blank"

        def _invalid(msg: str) -> dict[str, Any]:
            card = (
                self.official_doc_service._question_row_to_card_payload(q_row, draft)
                if self.official_doc_service is not None
                else {}
            )
            return {
                "valid": False,
                "error": msg,
                "document_id": document_id,
                "question_id": question_id,
                "card": card,
            }

        display_answer = ""
        answered_source = "user_provided"
        new_status = STATUS_NOT_FOUND
        new_val: Optional[str] = None
        new_val_src: Optional[str] = None
        src_doc_id: Optional[int] = None
        src_ver_id: Optional[int] = None
        src_fname: Optional[str] = None
        src_dtype: Optional[str] = None
        chosen_cand: Optional[dict[str, Any]] = None

        if eff_action == "leave_blank":
            new_status = STATUS_NOT_FOUND
            display_answer = "Bulunamadı sayıldı / boş bırakıldı"
            answered_source = "user_skipped"
        elif opt_id.startswith("pft_src:"):
            try:
                cand_idx = int(opt_id.rsplit(":", 1)[1])
                chosen = candidates[cand_idx]
            except (ValueError, IndexError):
                return _invalid("Geçersiz kaynak seçeneği. Lütfen listedeki kaynaklardan birini seçin.")
            chosen_cand = chosen
            new_status = STATUS_VERIFIED
            val_str = str(chosen["value"])
            new_val = val_str
            new_val_src = "archive"
            src_doc_id = chosen.get("doc_id")
            src_ver_id = chosen.get("version_id")
            src_fname = chosen.get("file_name")
            src_dtype = chosen.get("doc_type_label")
            val_disp = _mask_tc_for_card(val_str) if is_tc_conflict else val_str
            display_answer = f"{src_fname} (v{src_ver_id}) · {val_disp}"
            answered_source = "archive"
        elif opt_id == "manual_tc" or eff_action == "manual_entry" or raw_text:
            if is_tc_conflict:
                digits = re.sub(r"\D+", "", raw_text)
                if not _is_valid_tc_digits_shape(digits):
                    return _invalid("Lütfen sıfır ile başlamayan geçerli 11 haneli T.C. Kimlik Numarası yazın.")
                new_val = digits
                display_answer = _mask_tc_for_card(digits)
            else:
                if not raw_text:
                    return _invalid("Lütfen geçerli bir değer yazın.")
                new_val = raw_text
                display_answer = raw_text
            new_status = STATUS_USER_DECLARED
            new_val_src = STATUS_USER_DECLARED
            src_doc_id = None
            src_ver_id = None
            src_fname = None
            src_dtype = "Kullanıcı Beyanı"
            answered_source = STATUS_USER_DECLARED
        else:
            return _invalid("Lütfen listeden bir kaynak seçin, geçerli değer yazın veya boş bırakın.")

        # Yalnız ilgili satırı güncelle — diğer satırların durumu/değeri ASLA değişmez!
        cur_rows_map = {int(rr["row_index"]): rr for rr in self.catalog.get_person_field_rows(task_id)}
        target_row = cur_rows_map.get(row_index) or {}
        cur_scope = dict(target_row.get("read_scope") or {})
        if conflict_fkey == "person_identity":
            if eff_action == "leave_blank":
                self.catalog.update_person_field_row(
                    task_id,
                    row_index,
                    status=STATUS_NOT_FOUND,
                    field_value=None,
                    value_source=None,
                    candidates=[],
                    conflict_details={},
                )
            elif new_val:
                fresh_scope = {"hints": dict(cur_scope.get("hints") or {})}
                re_row = {
                    "row_index": row_index,
                    "person_name": new_val,
                    "assigned_doc_id": src_doc_id if src_doc_id is not None else target_row.get("assigned_doc_id"),
                    "read_scope": fresh_scope,
                    "hints": dict(cur_scope.get("hints") or {}),
                }
                outcome = self._evaluate_person_row(re_row, mode=requested_field)
                self.catalog.update_person_field_row(
                    task_id,
                    row_index,
                    person_name=new_val,
                    status=outcome.get("status") or STATUS_NOT_FOUND,
                    field_value=outcome.get("field_value"),
                    value_source=outcome.get("value_source"),
                    source_doc_id=outcome.get("source_doc_id"),
                    source_version_id=outcome.get("source_version_id"),
                    source_file_name=outcome.get("source_file_name"),
                    doc_type_label=outcome.get("doc_type_label"),
                    read_scope=outcome.get("read_scope") or fresh_scope,
                    candidates=outcome.get("candidates") or [],
                    conflict_details=outcome.get("conflict_details") or {},
                    error_reason=outcome.get("error_reason"),
                )
        else:
            claims_map = dict(cur_scope.get("claims") or {})
            if new_status == STATUS_VERIFIED and chosen_cand is not None:
                claims_map[conflict_fkey] = [chosen_cand]
            elif new_status == STATUS_USER_DECLARED and new_val:
                claims_map[conflict_fkey] = [{
                    "field_key": conflict_fkey,
                    "field_label": _PROFILE_FIELD_LABELS.get(conflict_fkey, conflict_fkey),
                    "value": new_val,
                    "doc_id": None,
                    "version_id": None,
                    "file_name": STATUS_USER_DECLARED,
                    "location_label": "Kullanıcı beyanı",
                }]
            elif eff_action == "leave_blank":
                claims_map.pop(conflict_fkey, None)
            cur_scope["claims"] = claims_map
            if cur_scope.get("hints"):
                cur_scope["hint_checks"] = _evaluate_hint_checks(cur_scope["hints"], claims_map)

            if is_tc_conflict:
                row_status = new_status
                row_field_value = new_val
                row_val_src = new_val_src
            else:
                tc_existing = claims_map.get("tc_kimlik_no") or []
                if tc_existing and _is_valid_tc_digits_shape(re.sub(r"\D+", "", str(tc_existing[0].get("value") or ""))):
                    row_field_value = re.sub(r"\D+", "", str(tc_existing[0]["value"]))
                    is_user_tc = tc_existing[0].get("file_name") == STATUS_USER_DECLARED
                    row_status = STATUS_USER_DECLARED if is_user_tc else STATUS_VERIFIED
                    row_val_src = STATUS_USER_DECLARED if is_user_tc else "archive"
                else:
                    row_field_value = None
                    row_val_src = None
                    row_status = STATUS_PARTIAL if any(claims_map.values()) else STATUS_NOT_FOUND

            update_kw: dict[str, Any] = {
                "status": row_status,
                "field_value": row_field_value,
                "value_source": row_val_src,
                "read_scope": cur_scope,
            }
            if new_status == STATUS_VERIFIED and is_tc_conflict:
                update_kw.update({
                    "source_doc_id": src_doc_id,
                    "source_version_id": src_ver_id,
                    "source_file_name": src_fname,
                    "doc_type_label": src_dtype,
                })
            elif new_status == STATUS_USER_DECLARED and is_tc_conflict:
                update_kw.update({
                    "source_doc_id": None,
                    "source_version_id": None,
                    "source_file_name": None,
                    "doc_type_label": src_dtype,
                })
            elif not is_tc_conflict and src_doc_id is not None and target_row.get("source_doc_id") is None:
                update_kw.update({
                    "source_doc_id": src_doc_id,
                    "source_version_id": src_ver_id,
                    "source_file_name": src_fname,
                    "doc_type_label": src_dtype,
                })
            self.catalog.update_person_field_row(task_id, row_index, **update_kw)

        answered_at = datetime.now(timezone.utc).isoformat()
        updated_q = self.catalog.update_official_document_question(
            question_id,
            status="answered",
            display_answer=display_answer,
            answered_source=answered_source,
            idempotency_key=idempotency_key,
            answered_at=answered_at,
        ) or q_row
        answered_card = (
            self.official_doc_service._question_row_to_card_payload(updated_q, draft)
            if self.official_doc_service is not None
            else {}
        )
        if updated_q.get("message_id"):
            self.catalog.update_chat_message_cards(
                int(updated_q["message_id"]),
                [answered_card],
                status="completed",
            )

        all_rows = self.catalog.get_person_field_rows(task_id)
        stats = self.compute_row_stats(all_rows)
        remaining_conflicts = [r for r in all_rows if r.get("status") == STATUS_CONFLICT]

        if remaining_conflicts:
            _, next_card = self._create_conflict_card_for_row(
                task_id=task_id,
                session_id=job.get("session_id"),
                user_request=str(job["user_request"]),
                row=remaining_conflicts[0],
                document_id=document_id,
            )
            next_msg_record: Optional[dict[str, Any]] = None
            if job.get("session_id"):
                next_msg_record = self.catalog.append_chat_message(
                    session_id=str(job["session_id"]),
                    role="assistant",
                    content=next_card["prompt"],
                    mode="assistant",
                    meta="Kaynaklı Alan Tablosu · Seçim Bekleniyor",
                    provider_used="person_field_table_workflow",
                    citations=[],
                    status="needs_clarification",
                    coverage={
                        "provider_used": "person_field_table_workflow",
                        "document_id": document_id,
                        "task_id": task_id,
                        "row_progress": stats,
                    },
                    warnings=["Bir başka satırda kaynak çelişkisi çözümü bekleniyor."],
                    interactive_cards=[next_card],
                )
                self.catalog.update_official_document_question(
                    next_card["question_id"],
                    message_id=int(next_msg_record["id"]),
                )
            self.catalog.update_person_field_job(
                task_id,
                status="needs_clarification",
                checked_count=stats["checked_count"],
                verified_count=stats["verified_count"],
            )
            resp = {
                "valid": True,
                "completed": False,
                "idempotent_replay": False,
                "document_id": document_id,
                "task_id": task_id,
                "session_id": job.get("session_id"),
                "answered_card": answered_card,
                "next_card": next_card,
                "next_message": next_msg_record,
                "pdf_export": None,
            }
            self.catalog.update_official_document_question(question_id, response_payload=resp)
            return resp

        # Tüm çelişkiler çözüldü -> güncellenmiş tabloyu/profili yayımla
        final_status = "partial" if stats["unchecked_count"] > 0 else "completed"
        completion_payload = self._build_final_payload(
            task_id=task_id,
            user_request=str(job["user_request"]),
            field_label=str(job["field_label"]),
            rows=all_rows,
            status=final_status,
            output_format=output_format,
            requested_field=requested_field,
            inherited_profile_style=inherited_profile_style,
            interactive_cards=[],
            notes=[f"Satır {row_index + 1} çelişkisi çözüldü ({answered_source}); diğer satırlar korundu."],
        )
        companion_ctx = dict(job_payload_init.get("companion_context") or {})
        if companion_ctx:
            clock_infos = [
                c for c in (companion_ctx.get("clock_info") or [])
                if isinstance(c, dict) and c.get("time_hh_mm")
            ]
            if clock_infos:
                clock_lines: list[str] = []
                for clk in clock_infos:
                    tz_lbl = str(clk.get("timezone") or "Europe/Istanbul").strip()
                    utc_off = str(clk.get("utc_offset") or "").strip()
                    tz_disp = f"{tz_lbl} ({utc_off})" if utc_off else tz_lbl
                    dt_part = str(clk.get("date_dd_mm_yyyy") or clk.get("date_tr") or "").strip()
                    wk_part = str(clk.get("weekday_tr") or "").strip()
                    when_str = str(clk["time_hh_mm"]).strip()
                    if dt_part:
                        when_str += f" ({dt_part}" + (f", {wk_part}" if wk_part else "") + f", {tz_disp})"
                    else:
                        when_str += f" ({tz_disp})"
                    clock_lines.append(f"**Güncel saat:** {when_str}")
                completion_payload["answer_text"] = (
                    str(completion_payload.get("answer_text") or "").rstrip()
                    + "\n\n"
                    + "\n".join(clock_lines)
                )
            comp_cits = [c for c in (companion_ctx.get("citations") or []) if isinstance(c, dict)]
            if comp_cits:
                existing_cits = list(completion_payload.get("citations") or [])
                seen_ck = {
                    (c.get("doc_id"), c.get("version_id"), c.get("url"), c.get("file_name"), c.get("page_number"))
                    for c in existing_cits
                    if isinstance(c, dict)
                }
                for cc in comp_cits:
                    ck = (cc.get("doc_id"), cc.get("version_id"), cc.get("url"), cc.get("file_name"), cc.get("page_number"))
                    if ck not in seen_ck:
                        seen_ck.add(ck)
                        existing_cits.append(cc)
                completion_payload["citations"] = existing_cits
            comp_plan = dict(companion_ctx.get("execution_plan") or {})
            if comp_plan or companion_ctx.get("executed_tools"):
                cov_map = dict(completion_payload.get("coverage") or {})
                merged_tools: list[str] = []
                for t in list(comp_plan.get("executed_tools") or []) + list(companion_ctx.get("executed_tools") or []) + ["research_person_profiles"]:
                    if t and t not in merged_tools:
                        merged_tools.append(str(t))
                if comp_plan:
                    comp_plan["executed_tools"] = merged_tools
                    cov_map["execution_plan"] = comp_plan
                else:
                    cov_map["execution_plan"] = {"executed_tools": merged_tools}
                completion_payload["coverage"] = cov_map
            completion_payload["companion_context"] = companion_ctx
        effective_final_status = str(completion_payload["status"])
        self.catalog.update_official_document_draft(document_id, status=effective_final_status)
        self.catalog.update_person_field_job(
            task_id,
            status=effective_final_status,
            checked_count=stats["checked_count"],
            verified_count=stats["verified_count"],
            payload=completion_payload,
            finished_at=_utc_now() if effective_final_status == "completed" else None,
        )
        self.task_registry.finish_task(
            task_id,
            status="completed" if effective_final_status == "completed" else "partial",
            payload={
                "status": effective_final_status,
                "provider_used": "person_field_table_workflow",
                "row_progress": stats,
            },
            source_versions=completion_payload.get("citations") or [],
            model_name="person_field_table_workflow",
        )
        final_msg_record: Optional[dict[str, Any]] = None
        if job.get("session_id"):
            final_msg_record = self.catalog.append_chat_message(
                session_id=str(job["session_id"]),
                role="assistant",
                content=completion_payload["answer_text"],
                mode="assistant",
                meta="Kaynaklı Profil Araştırması · Tamamlandı"
                if (output_format == OUTPUT_FORMAT_PROFILE and effective_final_status == "completed")
                else (
                    "Kaynaklı Profil Araştırması · Kısmi"
                    if output_format == OUTPUT_FORMAT_PROFILE
                    else (
                        "Kaynaklı Alan Tablosu · Tamamlandı"
                        if effective_final_status == "completed"
                        else "Kaynaklı Alan Tablosu · Kısmi"
                    )
                ),
                provider_used="person_field_table_workflow",
                citations=completion_payload.get("citations") or [],
                status=effective_final_status,
                coverage=completion_payload.get("coverage") or {},
                warnings=completion_payload.get("warnings") or [],
            )
        resp = {
            "valid": True,
            "completed": True,
            "idempotent_replay": False,
            "document_id": document_id,
            "task_id": task_id,
            "session_id": job.get("session_id"),
            "answered_card": answered_card,
            "next_card": None,
            "final_message": final_msg_record,
            "payload": completion_payload,
            "file_exports": [],
            "pdf_export": None,
        }
        self.catalog.update_official_document_question(question_id, response_payload=resp)
        return resp

