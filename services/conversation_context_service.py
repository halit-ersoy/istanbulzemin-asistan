"""İstanbulzemin AI — Ortak Sohbet Bağlamı ve Devamlılık Hazırlayıcı Servisi (B07 + Oturum Devamlılığı).

Genel asistan, normal arşiv sorgusu ve planlı araştırma modlarının tamamında
tek bir oturuma (`session_id`) ait konuşma bağlamını tutarlı şekilde çözümler:
- Önceki asistan yanıtlarını düzenleme ve konuşma kaydı (transcript) amacıyla
  erişilebilir tutar; ancak arşiv/sayısal doğrulama sorularında önceki asistan
  metnini doğrulanmış arşiv kanıtı saymaz ve arşiv kaynağından yeniden doğrulanmasını zorlar.
- Yakın mesajları modelin bağlam bütçesine göre aktarır; daha eski kısım için
  ilk amaç, kullanıcı tercihleri, sonradan yapılan düzeltmeler, seçilen kaynaklar,
  üzerinde çalışılan belge/taslak sürümleri ve açık soruları özgün mesaj
  kimliklerine (`message_id`) ve taslak kimliklerine (`document_id`) bağlı kısa
  bir oturum özetinde (`session_summary`) tutar.
- Kullanıcı "ilk mesajım", "ilk taslak", "ilk yazdığın yazı", "önce ne cevap vermiştin"
  veya "aynen ne yazmıştın?" dediğinde özetten tahmin yürütmeden ilgili özgün
  mesajı (`referenced_messages`) SQLite kayıtlarından doğrudan getirir.
- "Bunu PDF yap", "sadece tarihi kaldır", "ikinci paragrafı kısalt" gibi kısa takip
  komutlarını doğru hedef mesaja ve doğru taslak sürümüne (`target_draft`) bağlar;
  konuşmada iki makul aday varsa adlarını gösterip kısa netleştirme sorusu açar.
- T.C. kimlik numarası gibi hassas alanları sohbet özetine veya geçmişe açık
  kopyalamaz; maskeler ve yetkili taslak kaydına (`document_id`) başvurur.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from models.catalog_model import CatalogModel, normalize_turkish
from services.answer_validation import (
    _SITE_GENERIC_WORDS,
    _extract_case_person_and_context,
    _extract_davalar_person_from_path,
    _extract_folder_path,
    _is_lawsuit_query_text,
    _names_match_folded,
)
from services.official_document_service import (
    _extract_company_from_text,
    _extract_explicit_company,
    _extract_person_name,
    _extract_project_from_text,
    _extract_project_or_site,
    _is_valid_company_suffix_candidate,
    detect_tc_preference,
    is_forbidden_issuing_company,
    redact_tc_numbers_in_text,
)
from services.password_vault_service import (
    PasswordVaultService,
    extract_vault_entry_ids,
    has_vault_sources,
    redact_vault_secrets,
)
from services.person_field_table_service import (
    _format_display_person_name,
    _looks_like_explicit_person_entry,
    parse_explicit_person_field_request,
    parse_multi_person_profile_request,
    parse_person_profile_request,
)
from services.query_planner_service import QueryPlannerService

_SHARED_PLANNER = QueryPlannerService()

_YEAR_RE = re.compile(r"(?<![\w-])((?:19|20)\d{2})(?![\w-])")
_CODE_RE = re.compile(r"\b[A-ZÇĞİÖŞÜ0-9]{1,8}-[A-ZÇĞİÖŞÜ0-9]{2,6}(?:-[A-ZÇĞİÖŞÜ0-9]{2,6})*\b", re.IGNORECASE)
_RESTRICTIVE_FILTER_RE = re.compile(
    r"\b(?:sadece|yalnizca|yalniz)\s+([a-z0-9çğıöşü]+(?:\s+[a-z0-9çğıöşü]+){0,2})",
    re.IGNORECASE,
)
_ROLE_FILTER_NON_ROLE_WORDS = {
    "icin", "olan", "ait", "gore", "nedir", "nelerdir", "kac", "toplam",
    "ortalama", "belge", "belgeden", "belgeler", "belgelerden", "dosya",
    "dosyadan", "tarihi", "tarih", "kaldir", "sil", "cikar", "ikinci",
    "birinci", "ucuncu", "paragraf", "paragrafi", "tablo",
    "saat", "saati", "saatini", "saatleri", "dakika", "saniye", "zaman",
    "simdi", "su", "an", "bugun", "istanbul", "utc", "gmt",
    "arsiv", "arsivden", "arsivde", "arsive", "arsivi",
    "web", "webden", "webde", "internet", "internetten", "internette",
    "kurum", "kayit", "kayitlari", "kayitlarindan", "kayitlarimizdan",
    "yaz", "yazin", "soyle", "goster", "bildir", "ver", "bak", "ara", "arastir", "getir",
    "cevap", "yanit", "metin", "metni", "ozet", "kisa", "net",
}
_TOPIC_SHIFT_PREFIX_RE = re.compile(
    r"^\s*(?:yeni\s+konu|baska\s+konu|farkli\s+konu|konuyu\s+degistirelim)\s*[:\-]?",
    re.IGNORECASE,
)
_PLACE_ANAPHORA_RE = re.compile(
    r"\b(?:oraya|orada|orasi|oranin|oradaki|buraya|burada|burasi|buranin|buradaki|ilgili\s+eski)\b",
    re.IGNORECASE,
)
_PERSON_GROUP_ANAPHORA_RE = re.compile(
    r"\b(?:(?:bu|su|yukaridaki|onceki|bahsedilen|soz\s+konusu)\s+(?:(?:\d+|iki|uc|dort|bes|alti|yedi|sekiz|dokuz|on)\s+)?(?:kisi\w*|personel\w*|calisan\w*|aday\w*|isim\w*)|bunlar\w*)\b",
    re.IGNORECASE,
)
_ORDINAL_PERSON_PATTERNS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\b(?:birinci(?:si(?:ni|ne|nde)?)?|1\.\s*(?:kisi|isim)?|ilki(?:ni|ne)?|ilk\s+kisi\w*)\b", re.IGNORECASE), 0),
    (re.compile(r"\b(?:ikinci(?:si(?:ni|ne|nde)?)?|2\.\s*(?:kisi|isim)?)\b", re.IGNORECASE), 1),
    (re.compile(r"\b(?:ucuncu(?:su(?:nu|ne|nde)?)?|3\.\s*(?:kisi|isim)?)\b", re.IGNORECASE), 2),
    (re.compile(r"\b(?:dorduncu(?:su(?:nu|ne|nde)?)?|4\.\s*(?:kisi|isim)?)\b", re.IGNORECASE), 3),
    (re.compile(r"\b(?:besinci(?:si(?:ni|ne|nde)?)?|5\.\s*(?:kisi|isim)?)\b", re.IGNORECASE), 4),
    (re.compile(r"\b(?:sonuncu(?:su(?:nu|ne|nde)?)?|en\s+son\s+kisi\w*)\b", re.IGNORECASE), -1),
)
_NON_PERSON_ORDINAL_NOUN_RE = re.compile(
    r"\b(?:birinci|1\.|ikinci|2\.|ucuncu|3\.|ilk|son)\s+(?:mesaj\w*|soru\w*|istek\w*|isteg\w*|taslak\w*|taslag\w*|yazi\w*|metin\w*|cevap\w*|yanit\w*|paragraf\w*|belge\w*|dosya\w*|sozlesme\w*|rapor\w*|satir\w*|sayfa\w*|adim\w*)\b",
    re.IGNORECASE,
)
_ORDINAL_ITEM_WORD_MAP = {
    "birinci": 1, "ilk": 1, "ikinci": 2, "ucuncu": 3, "dorduncu": 4, "besinci": 5,
    "altinci": 6, "yedinci": 7, "sekizinci": 8, "dokuzuncu": 9, "onuncu": 10,
}
_ORDINAL_LIST_REF_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(\d{1,2})\s*\.\s*(?:madde\w*|sira\w*|secenek\w*|oge\w*|proje\w*|santiye\w*|kalem\w*|kayit\w*)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(\d{1,2})\s*(?:numarali|nolu)\s+(?:madde\w*|sira\w*|secenek\w*|oge\w*|proje\w*|santiye\w*|kalem\w*|kayit\w*)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(birinci|ikinci|ucuncu|dorduncu|besinci|altinci|yedinci|sekizinci|dokuzuncu|onuncu)\s+"
        r"(?:madde\w*|sira\w*|secenek\w*|oge\w*|proje\w*|santiye\w*|kalem\w*)\b",
        re.IGNORECASE,
    ),
)

_SAME_YEAR_MARKERS = (
    "ayni yil",
    "o yil",
    "ayni donem",
    "o donem",
    "ayni senenin",
    "ayni sene",
)
_OTHER_DOC_MARKERS = (
    "diger belge",
    "oteki belge",
    "diger dosya",
    "oteki dosya",
    "diger sozlesme",
    "oteki sozlesme",
    "diger rapor",
    "ikinci belge",
    "ikinci dosya",
    "digeri",
    "oteki",
)
_SAME_DOC_MARKERS = (
    "bu belge",
    "bu dosya",
    "bu sozlesme",
    "bu rapor",
    "ayni belge",
    "ayni dosya",
    "ayni sozlesme",
    "o belge",
    "o dosya",
    "yukaridaki belge",
    "bunun ",
    "bununla",
    "belgenin tamam",
    "raporun tamam",
)
_ELLIPTICAL_PREFIXES = (
    "peki",
    "ya ",
    "simdi",
    "yalnizca",
    "yalniz",
    "sadece",
    "ayni ",
    "bunun ",
    "o yil",
    "diger ",
    "oteki ",
)
_STOP_ONLY = {
    "peki", "ya", "simdi", "icin", "ile", "ve", "veya", "olan", "ait", "gore",
    "sadece", "yalnizca", "yalniz", "ayni", "yil", "yili", "yilinda", "yilin", "yila",
    "donem", "donemi", "doneminde", "belge", "belgesi", "belgeyi", "belgede",
    "dosya", "dosyasi", "dosyayi", "dosyada",
    "nedir", "nelerdir", "nasil", "kac", "kactir", "ne", "kadar", "olur",
}

_ARCHIVE_REVERIFY_MARKERS = (
    "dogrula",
    "teyit",
    "kontrol et",
    "dogru mu",
    "emin misin",
    "gercekten",
    "soyledigin tutar",
    "yazdigin tutar",
    "dedigin tutar",
    "verdigin tutar",
    "soyledigin rakam",
    "yazdigin rakam",
    "soyledigin bedel",
    "soyledigin sayi",
    "bu tutar dogru",
    "tutar dogru mu",
    "rakam dogru mu",
)

_ATTACHED_DOC_REF_RE = re.compile(
    r"\b(?:belge(?:m|mde|mdeki|mi|min)?|dosya(?:m|mda|mdaki|mi|min)?|(?:ekli|ekteki)\s+(?:dosya|belge|rapor|tablo)\w*)\b",
    re.IGNORECASE,
)
_RETRY_QUERY_RE = re.compile(
    r"\b(?:tekrar\s*dene\w*|yeniden\s*dene\w*|tekrar\s*yap\w*|yeniden\s*yap\w*|devam\s*et\w*|aynen\s*uygula\w*|ayni\s*sekilde\s*(?:uygula|yap|dene)\w*)\b",
    re.IGNORECASE,
)

_ACTION_ACK_FOLLOWUP_RE = re.compile(
    r"^(?:(?:evet|tamam|simdi|artik|hemen|dosya(?:yi|si)?|excel(?:i)?|word(?:u)?|belge(?:yi)?|islem(?:i)?)\s+){0,2}"
    r"(?:kapattim|kapadim|kapatildi|actim|acildi|tamam|tamamdir|hallettim|halloldu|hazir|hazirdir|"
    r"yaptim|yapildi|kaydettim|kaydedildi|duzelttim|duzeltildi|onayladim|onaylandi|"
    r"gonderdim|bitti|oldu|devam(?:\s+et\w*)?)$",
    re.IGNORECASE,
)

_EMAIL_REF_MARKERS = (
    "bu e-posta",
    "bu eposta",
    "bu mail",
    "bu teklif",
    "bu yilki teklif",
    "gelen teklif",
    "maildeki teklif",
    "e-postadaki",
    "epostadaki",
)

_PERSON_LIST_CONTEXT_RE = re.compile(
    r"\b(?:personel\w*|calisan\w*|isci\w*|sigortali\w*|katilimci\w*|davali\w*|davaci\w*|"
    r"kisi\w*|isim\w*|listele|liste|kimdir|kimlerdir|ozluk|profil\w*|alt\s+alta)\b",
    re.IGNORECASE,
)

_LOCATION_HINT_RE = re.compile(
    r"(?:^|[.,;!?\n]|\b(?:ve|ile|ayrica|ama|ancak|fakat|bak|icin)\b)\s*"
    r"([A-Za-z0-9ÇĞİÖŞÜçğıöşü_.\-/\\]{2,40}(?:\s+[A-Za-z0-9ÇĞİÖŞÜçğıöşü_.\-/\\]{2,40}){0,3})\s+"
    r"(klas[öo]r[üu]n?(?:de|nde|ne|e|ün\s+i[çc]inde|un\s+icinde)|"
    r"dosyas[ıi]n?(?:da|nda|na|a|ın\s+i[çc]inde|in\s+icinde)|"
    r"dizin(?:inde|ine|i\s+alt[ıi]nda))\b",
    re.IGNORECASE,
)

_LOCATION_HINT_STOPWORDS = frozenset({
    "bu", "su", "o", "bir", "iki", "uc", "hangi", "tum", "butun", "her",
    "ekli", "ekteki", "ayni", "onceki", "yukaridaki", "ilgili", "sonraki",
    "ve", "veya", "ile", "ama", "fakat", "ancak", "lutfen", "arsivde", "arsivdeki",
    "bizim", "oradaki", "buradaki", "yeni", "eski", "dosya", "klasor", "dizin", "belge",
    "var", "yok", "bak", "icin", "de", "da",
})

_FORMAT_COMPLAINT_RE = re.compile(
    r"\b(?:sekil|sekli|format|formati|bicim|bicimi|duzen|duzeni|tasarim|gorunum|tablo\s+duzeni|sutun\w*)\s+"
    r"(?:degismis|bozulmus|kaymis|yanlis|hatali|farkli|olmamis)\b",
    re.IGNORECASE,
)

_NUMERIC_CORRECTION_CUE_RE = re.compile(
    r"\b(?:dogru\s+degil|yanlis(?:\s+hesap\w*|\s+olmus|\s+cikmis|\s+yaz\w*|!|\s|$)|"
    r"hatali(?:\s+hesap\w*|\s+olmus|\s+cikmis|\s+yaz\w*)?|dogrusu|aslinda|duzeltiyorum)\b",
    re.IGNORECASE,
)

_FIRST_USER_MSG_MARKERS = (
    "ilk mesajim",
    "ilk mesajimda",
    "1. mesajim",
    "birinci mesajim",
    "ilk sorum",
    "ilk sorumda",
    "ilk istegim",
    "ilk istegimde",
    "basta ne istemistim",
    "en basta ne istemistim",
    "sohbetin basinda ne istemistim",
    "ilk basta hangi",
)

_FIRST_DRAFT_MARKERS = (
    "ilk taslak",
    "ilk taslag",
    "ilk yazdigin",
    "ilk hazirladigin",
    "ilk urettigin",
    "ilk cevabin",
    "ilk yanitin",
    "ilk metin",
    "ilk metnin",
    "ilk yazi",
    "ilk yazin",
    "birinci taslak",
    "1. taslak",
)

_PRIOR_ASSISTANT_RECALL_MARKERS = (
    "ne demistin",
    "bana ne demistin",
    "once ne cevap vermistin",
    "bana once ne cevap vermistin",
    "sen bana once ne cevap vermistin",
    "ne cevap vermistin",
    "aynen ne yazmistin",
    "bana ne yazmistin",
    "onceki yanitinda ne",
    "onceki cevabinda ne",
    "az once ne dedin",
    "az once ne yazdin",
)

_CURRENT_COMPANY_QUESTION_MARKERS = (
    "simdi hangi firmayi",
    "su an hangi firmayi",
    "guncel firma",
    "hangi firmayi kullanacagiz",
    "hangi firma adini kullanacagiz",
    "hangi sirketi kullanacagiz",
    "son firma adi ne",
    "guncel sirket",
)

_PRIOR_REPLY_PDF_MARKERS = (
    "verdigin yanit",
    "verdigin cevab",
    "verdigin cevap",
    "yazdigin yanit",
    "yazdigin cevab",
    "yazdigin cevap",
    "yazdigin metin",
    "yazdigin metni",
    "son yanit",
    "son cevab",
    "son cevap",
    "yukaridaki yanit",
    "yukaridaki cevab",
    "bunu pdf",
    "pdf yap iste",
    "pdf'e cevir",
    "pdfe cevir",
    "pdf'ye cevir",
    "pdfye cevir",
    "pdf cevir",
    "pdf olarak cevir",
    "yanita gore pdf",
    "cevaba gore pdf",
)

_DRAFT_EDIT_OR_EXPORT_MARKERS = (
    "bunu pdf yap",
    "bunu pdf olarak",
    "bu yaziyi pdf",
    "bu metni pdf",
    "yukaridaki yaziyi pdf",
    "yukaridaki metni pdf",
    "onceki yaziyi genislet",
    "yaziyi genislet",
    "metni genislet",
    "taslagi genislet",
    "bu yaziyi genislet",
    "bu metni genislet",
    "ilk yaziyi genislet",
    "ilk taslagi genislet",
    "son yaziyi genislet",
    "son taslagi genislet",
    "paragrafi genislet",
    "daha detayli yaz",
    "daha ayrintili yaz",
    "daha ayrintili",
    "ayrintilandir",
    "yaziyi detaylandir",
    "metni detaylandir",
    "paragrafi kisalt",
    "paragrafini kisalt",
    "paragrafi degistir",
    "paragrafini degistir",
    "paragrafi guncelle",
    "paragrafini guncelle",
    "paragrafi yeniden yaz",
    "paragrafini yeniden yaz",
    "aciklama paragrafini",
    "aciklama paragrafi",
    "etki paragrafini",
    "etki paragrafi",
    "degerlendirme paragrafini",
    "yorum paragrafini",
    "birinci paragraf",
    "ikinci paragraf",
    "ucuncu paragraf",
    "1. paragraf",
    "2. paragraf",
    "3. paragraf",
    "ilk paragraf",
    "son paragraf",
    "sadece tarihi kaldir",
    "yalnizca tarihi kaldir",
    "tarihi kaldir",
    "tarih satirini kaldir",
    "guncel firma adiyla",
    "yeni firma adiyla",
    "duzelttigim firma adiyla",
    "ve tc ekle",
    "ve t.c. ekle",
    "tc ekle",
    "t.c. ekle",
    "tc numarasini ekle",
    "kimlik numarasini ekle",
)

_NUMERIC_CLAIM_RE = re.compile(
    r"(?<!\w)\d{1,3}(?:\.\d{3})+(?:,\d+)?\s*(?:TL|TRY|USD|EUR|₺|\$|€)?|\b\d+(?:[.,]\d+)?\s*(?:TL|TRY|USD|EUR|₺|\$|€)\b",
    flags=re.IGNORECASE,
)


def _redact_numeric_claims_for_verification(text: str) -> str:
    """Doğrulama sorgularında önceki asistan yanıtındaki sayısal/tutar iddialarını gizler ki kanıt sanılmasın."""
    if not text:
        return ""
    return _NUMERIC_CLAIM_RE.sub("[ÖNCEKİ_TUTAR_İDDİASI_ARŞİVDEN_DOĞRULANMALI]", text)


def _split_clean_paragraphs(text: str) -> list[str]:
    """Bir asistan yanıtını veya taslak metnini başlık/imza/meta satırlarını ayırarak anlamlı paragraflara böler."""
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return []
    blocks = [b.strip() for b in re.split(r"\n\s*\n", raw) if b.strip()]
    paragraphs: list[str] = []
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        # Tek satırlık başlık veya Tarih/Konu/İmza meta bloklarını gövde paragrafından ayır
        body_lines: list[str] = []
        for ln in lines:
            if ln.startswith("#"):
                continue
            if re.match(r"^(?:tarih|konu|sayı|sayi)\s*[:\-]", ln, flags=re.IGNORECASE) and len(ln) < 100:
                continue
            if re.match(
                r"^(?:yetkili\s+imza|imza\s*[:\-]|adı\s+soyadı\s*/\s*unvanı)\b",
                ln,
                flags=re.IGNORECASE,
            ):
                continue
            body_lines.append(ln)
        joined = " ".join(body_lines).strip()
        if len(joined) >= 25 and len(joined.split()) >= 4:
            paragraphs.append(joined)
    if not paragraphs and blocks:
        for blk in blocks:
            clean_b = re.sub(r"^#+\s*", "", blk).strip()
            if clean_b:
                paragraphs.append(clean_b)
    return paragraphs


def shorten_paragraph_deterministically(paragraph: str) -> str:
    """Bir paragrafı ana fikrini ve ilk temel cümlesini koruyarak gerçek anlamda kısaltır."""
    clean = " ".join((paragraph or "").strip().split())
    if not clean:
        return ""
    # Türkçe unvan/şirket kısaltmalarındaki (A.Ş., Ltd., Şti., Tic., San., İnş., Müh., Dr., vb.) noktaları koru
    abbr_pattern = re.compile(
        r"\b(A\.Ş|Ltd|Şti|Tic|San|İnş|Müh|Dr|Prof|Doç|Av|No|vb|örn|vs)\.",
        flags=re.IGNORECASE,
    )
    protected = abbr_pattern.sub(r"\1<DOT>", clean)
    sentences = [
        s.replace("<DOT>", ".").strip()
        for s in re.split(r"(?<=[.!?])\s+", protected)
        if s and s.strip()
    ]
    if len(sentences) >= 2:
        first = sentences[0]
        # İlk cümle zaten paragraftan belirgin biçimde kısaysa onu döndür
        if len(first) <= int(len(clean) * 0.78):
            if first[-1] not in ".!?":
                first += "."
            return first
    # Tek uzun cümleyse veya ilk cümle çok uzunsa yan cümlecikleri (virgül/noktalı virgül/bağlaç) sadeleştir
    clauses = [c.strip() for c in re.split(r"\s*[;–—]\s*|\s*,\s+", clean) if c.strip()]
    if len(clauses) >= 2:
        core = clauses[0]
        if len(core.split()) < 5 and len(clauses) >= 2:
            core = f"{clauses[0]}, {clauses[1]}"
        # Yüklem sonda kaldıysa son parçadaki yüklemi koru
        last_words = clauses[-1].split()
        if not any(core.endswith(end) for end in ("dır.", "dir.", "dur.", "dür.", "tır.", "tir.", "tur.", "tür.", "acaktır.", "ecektir.", "mıştır.", "miştir.", "muştur.", "müştür.", "edilir.", "olunur.", ".")):
            if len(last_words) >= 2:
                tail_verb = " ".join(last_words[-2:])
                if tail_verb.lower() not in core.lower():
                    core = f"{core} {tail_verb}"
        core = core.rstrip(".,;: ") + "."
        if len(core) < len(clean):
            return core
    words = clean.split()
    if len(words) > 10:
        half = max(7, int(len(words) * 0.55))
        short_txt = " ".join(words[:half]).rstrip(".,;: ") + "."
        return short_txt
    return clean


def expand_paragraph_deterministically(
    paragraph: str,
    *,
    paragraph_index: int = 0,
    company: Optional[str] = None,
    project: Optional[str] = None,
    person: Optional[str] = None,
) -> str:
    """Bir taslak paragrafını özgün metnini ve tüm bilgilerini eksiksiz koruyarak kapsamlı biçimde genişletir."""
    clean = " ".join((paragraph or "").strip().split())
    if not clean:
        return ""
    if clean[-1] not in ".!?":
        clean += "."
    comp_label = (company or "").strip()
    proj_label = (project or "").strip()
    pers_label = (person or "").strip()

    if paragraph_index == 0:
        scope_parts: list[str] = []
        if proj_label:
            scope_parts.append(f"{proj_label} sahasındaki teknik uygulama, saha koordinasyonu ve denetim süreçleri")
        else:
            scope_parts.append("saha uygulama, teknik koordinasyon ve kalite kontrol süreçleri")
        if comp_label:
            scope_parts.append(f"{comp_label} kurumsal prosedürleri ve yürürlükteki mevzuat hükümleri doğrultusunda")
        else:
            scope_parts.append("ilgili teknik şartnameler ve yürürlükteki mevzuat hükümleri doğrultusunda")
        if pers_label and pers_label.lower() not in clean.lower():
            addition = (
                f"Bu kapsamda {pers_label} sorumluluğunda yürütülecek {' '.join(scope_parts)} "
                f"iş programına uygun olarak eksiksiz şekilde takip edilecektir."
            )
        else:
            addition = (
                f"Bu çerçevede {' '.join(scope_parts)} iş programına, iş sağlığı ve güvenliği "
                f"standartlarına uygun olarak titizlikle yürütülecektir."
            )
    else:
        addition = (
            "Ayrıca yürütülen çalışmalara ilişkin tüm teknik kayıtlar, saha tespit tutanakları ve "
            "ilerleme bildirimleri düzenli periyotlarla ilgili birimlere raporlanarak arşivlenecektir."
        )
    if addition.lower() in clean.lower():
        addition = "Süreç kapsamındaki tüm uygulama ve denetim adımları kayıt altına alınarak ilgili paydaşlarla paylaşılmaktadır."
    return f"{clean} {addition}"


@dataclass
class PreparedConversationContext:
    """Tüm sorgu/araştırma/asistan modlarının tükettiği ortak bağlam sonucu."""

    session_id: Optional[str]
    original_query: str
    resolved_query: str
    prior_doc_ids: list[int] = field(default_factory=list)
    prior_files: list[dict[str, Any]] = field(default_factory=list)
    target_doc_ids: list[int] = field(default_factory=list)
    target_file_names: list[str] = field(default_factory=list)
    excluded_doc_ids: list[int] = field(default_factory=list)
    resolved_entities: list[str] = field(default_factory=list)
    resolved_years: list[str] = field(default_factory=list)
    active_filters: dict[str, Any] = field(default_factory=dict)
    context_used: dict[str, Any] = field(default_factory=dict)
    needs_clarification: bool = False
    clarification_question: Optional[str] = None
    clarification_options: list[str] = field(default_factory=list)
    sanitized_history: list[dict[str, str]] = field(default_factory=list)
    session_summary: dict[str, Any] = field(default_factory=dict)
    referenced_messages: list[dict[str, Any]] = field(default_factory=list)
    draft_versions: list[dict[str, Any]] = field(default_factory=list)
    target_draft: Optional[dict[str, Any]] = None
    active_workbook_edit: Optional[dict[str, Any]] = None
    session_attachments: list[dict[str, Any]] = field(default_factory=list)


class ConversationContextService:
    """B07 + Oturum Devamlılığı — Oturum bazlı ortak konuşma bağlamı, özet, mesaj geri çağırma ve taslak sürümü çözümleyicisi."""

    def __init__(
        self,
        catalog: Optional[CatalogModel] = None,
        *,
        recent_window_messages: int = 8,
        recent_char_budget: int = 7200,
    ) -> None:
        self.catalog = catalog
        self.recent_window_messages = max(4, int(recent_window_messages))
        self.recent_char_budget = max(2000, int(recent_char_budget))

    @staticmethod
    def _extract_codes(text: str) -> list[str]:
        matches = _CODE_RE.findall(text or "")
        return list(dict.fromkeys(m.upper() for m in matches if any(ch.isdigit() for ch in m)))

    @staticmethod
    def _extract_years(text: str) -> list[str]:
        return list(dict.fromkeys(_YEAR_RE.findall(text or "")))

    @staticmethod
    def _extract_role_filter(text: str) -> Optional[str]:
        norm = normalize_turkish((text or "").lower())
        if _SHARED_PLANNER._detect_output_constraints(text or "", norm).get("is_current_time_query"):
            return None
        m = _RESTRICTIVE_FILTER_RE.search(norm)
        if not m:
            return None
        phrase = m.group(1).strip()
        parts = [p for p in phrase.split() if p not in _ROLE_FILTER_NON_ROLE_WORDS]
        if not parts:
            return None
        return " ".join(parts)

    @staticmethod
    def _is_action_ack_followup(text: str) -> bool:
        norm = normalize_turkish((text or "").lower()).strip(" .!?,:;")
        if not norm:
            return False
        words = norm.split()
        if not (1 <= len(words) <= 4):
            return False
        return bool(_ACTION_ACK_FOLLOWUP_RE.fullmatch(norm))

    @staticmethod
    def _extract_user_location_hints(text: str) -> list[dict[str, Any]]:
        """Kullanıcının '<ad> dosyasında / klasöründe ...' gibi konum/klasör bildirimlerini çıkarır."""
        raw = " ".join((text or "").split()).strip()
        if not raw:
            return []
        hints: list[dict[str, Any]] = []
        seen_vals: set[str] = set()
        for m in _LOCATION_HINT_RE.finditer(raw):
            cand_raw = " ".join(m.group(1).split()).strip(" ,;:\"'“”")
            kw_norm = normalize_turkish(m.group(2).lower())
            toks = cand_raw.split()
            while toks and normalize_turkish(toks[0].lower()) in _LOCATION_HINT_STOPWORDS:
                toks.pop(0)
            while toks and normalize_turkish(toks[-1].lower()) in _LOCATION_HINT_STOPWORDS:
                toks.pop()
            if not toks:
                continue
            val = " ".join(toks).strip()
            val_norm = normalize_turkish(val.lower())
            if len(val_norm) < 3 or val_norm in _LOCATION_HINT_STOPWORDS or val_norm.isdigit():
                continue
            if val_norm in seen_vals:
                continue
            seen_vals.add(val_norm)
            hint_type = "folder" if ("klasor" in kw_norm or "dizin" in kw_norm) else "file"
            has_ext = bool(re.search(r"\.[a-z0-9]{2,5}$", val_norm))
            hints.append(
                {
                    "kind": "location_hint",
                    "field": "folder_or_file",
                    "hint_type": hint_type,
                    "has_extension": has_ext,
                    "value": val,
                    "raw_text": m.group(0).strip(" ,;"),
                }
            )
        return hints

    @classmethod
    def has_archive_name_or_location_hint(cls, text: str) -> bool:
        """Asistan modunda hafif katalog çözümlemesi gerektiren açık dosya/klasör ipucu var mı?"""
        raw = (text or "").strip()
        if not raw:
            return False
        if cls._extract_user_location_hints(raw):
            return True
        if re.search(r"\b[\wçğıöşüÇĞİÖŞÜ\-]{2,}\.(?:pdf|docx?|xlsx?|xlsm|csv|txt)\b", raw, flags=re.IGNORECASE):
            return True
        norm = normalize_turkish(raw.lower())
        if re.search(r"\b(?:klasor(?:u|unde|une|unun)?|dizin(?:i|inde|ine)?|dosyasi(?:nda|na|nin)?)\b", norm):
            return True
        return False

    @staticmethod
    def _extract_user_corrections(text: str) -> list[dict[str, Any]]:
        """Kullanıcının sayısal/olgusal düzeltmelerini ve biçim/çıktı itirazlarını çıkarır."""
        raw = " ".join((text or "").split()).strip()
        if not raw:
            return []
        norm = normalize_turkish(raw.lower().replace("’", "'"))
        out: list[dict[str, Any]] = []

        if _FORMAT_COMPLAINT_RE.search(norm):
            out.append(
                {
                    "kind": "format_complaint",
                    "field": "output_format",
                    "value": raw[:280],
                    "raw_text": raw[:280],
                }
            )

        # Doğrulama soruları ("doğru mu?", "emin misin?") düzeltme değildir
        is_question_only = bool(re.search(r"\bdogru\s+mu\b|\byanlis\s+mi\b", norm))
        if not is_question_only and _NUMERIC_CORRECTION_CUE_RE.search(norm):
            # "yanlış anlama", "yanlış hatırlamıyorsam" gibi sohbet kalıplarını ele
            if not re.search(r"\b(?:yanlis\s+anlama|yanlis\s+hatirlamiyorsam|yanlis\s+olmasin)\b", norm):
                num_pat = r"\d{1,3}(?:\.\d{3})+(?:,\d+)?(?:\s*(?:TL|TRY|USD|EUR|₺))?|\b\d+(?:,\d+|\.\d+)?(?:\s*(?:TL|TRY|USD|EUR|₺))?"
                cue_m = _NUMERIC_CORRECTION_CUE_RE.search(norm)
                from_val: Optional[str] = None
                to_val: Optional[str] = None
                if cue_m:
                    before_raw = raw[: cue_m.start()]
                    after_raw = raw[cue_m.end() :]
                    nums_before = re.findall(num_pat, before_raw, flags=re.IGNORECASE)
                    nums_after = re.findall(num_pat, after_raw, flags=re.IGNORECASE)
                    if nums_before:
                        from_val = " ".join(nums_before[-1].split())
                    if nums_after:
                        to_val = " ".join(nums_after[-1].split())
                if to_val or from_val or re.search(r"\b(?:tolam|toplam|tutar|vergi|hesap\w*|rakam|sayi|deger)\b", norm):
                    kind = "numeric_correction"
                    field_name = "numeric_value"
                else:
                    kind = "factual_correction"
                    field_name = "fact"
                out.append(
                    {
                        "kind": kind,
                        "field": field_name,
                        "from": from_val,
                        "to": to_val or raw[:280],
                        "value": to_val or raw[:280],
                        "raw_text": raw[:280],
                    }
                )
        return out

    @staticmethod
    def _extract_company_mention(text: str, project_or_site: Optional[str] = None) -> Optional[str]:
        """Kullanıcı mesajından ilk firma bildirimini veya sonraki firma düzeltmesini çıkarır."""
        raw = " ".join((text or "").strip().split())
        if not raw:
            return None

        # 1. Açık düzeltme / güncelleme kalıpları ("Firmayı X olarak güncelledik", "Firma adı X olsun", "Yeni firma X")
        corr_patterns = (
            r"(?:firmay[ıi]|şirketi|sirketi|firma\s+ad[ıi]n[ıi]|şirket\s+ad[ıi]n[ıi]|kurumu)\s+"
            r"([A-ZÇĞİÖŞÜ0-9][A-Za-z0-9ÇĞİÖŞÜçğıöşü&\-.]*(?:\s+[A-Za-z0-9ÇĞİÖŞÜçğıöşü&\-.]+){1,7})\s+"
            r"(?:olarak\s+(?:değiştir\w*|degistir\w*|düzelt\w*|duzelt\w*|güncelle\w*|guncelle\w*|kullan\w*|al\w*|belirle\w*)|yapal[ıi]m|yap\b|olsun\b)",
            r"(?:güncel\s+firma(?:\s+ad[ıi])?|yeni\s+firma(?:\s+ad[ıi])?|firma\s+ad[ıi]|düzenleyen\s+firma|işveren\s+firma|firma|şirket\s+ad[ıi])\s*[:\-]?\s*"
            r"([A-ZÇĞİÖŞÜ0-9][A-Za-z0-9ÇĞİÖŞÜçğıöşü&\-.]*(?:\s+[A-Za-z0-9ÇĞİÖŞÜçğıöşü&\-.]+){1,7}\s+"
            r"(?:A\.?\s*Ş\.?|A\.?\s*S\.?|Ltd\.?\s*Şti\.?|Ltd\.?\s*Sti\.?|Limited\s+Şirketi|Anonim\s+Şirketi))",
            r"(?:art[ıi]k|bundan\s+sonra|bunun\s+yerine)\s+"
            r"([A-ZÇĞİÖŞÜ0-9][A-Za-z0-9ÇĞİÖŞÜçğıöşü&\-.]*(?:\s+[A-Za-z0-9ÇĞİÖŞÜçğıöşü&\-.]+){1,7}\s+"
            r"(?:A\.?\s*Ş\.?|A\.?\s*S\.?|Ltd\.?\s*Şti\.?|Ltd\.?\s*Sti\.?|Limited\s+Şirketi|Anonim\s+Şirketi))",
        )
        for pat_idx, pat in enumerate(corr_patterns):
            m = re.search(pat, raw, flags=re.IGNORECASE)
            if m:
                cand = " ".join(m.group(1).split()).strip(" ,;\"'“”")
                cand = re.sub(
                    r"^(?:olarak|yerine|artık|artik|yeni|güncel|guncel|firma|şirket|sirket|adı|adi)\s+",
                    "",
                    cand,
                    flags=re.IGNORECASE,
                ).strip()
                if pat_idx >= 1 and not _is_valid_company_suffix_candidate(cand):
                    continue
                if cand and not is_forbidden_issuing_company(cand):
                    if not project_or_site or normalize_turkish(cand.lower()) != normalize_turkish(project_or_site.lower()):
                        return cand

        # 2. Genel açık firma çıkarımı (A.Ş. / Ltd. Şti. / Firma: ...)
        cand = _extract_explicit_company(raw, project_or_site=project_or_site)
        if not cand:
            cand = _extract_company_from_text(raw, project_or_site=project_or_site)
        if cand:
            # Baştaki "İlk mesajda / Merhaba / Firma olarak" gibi zarfları temizle
            cand = re.sub(
                r"^(?:merhaba\s*,?\s*|selam\s*,?\s*|lütfen\s+|lutfen\s+|bana\s+|biz\s+|"
                r"firma\s+olarak\s+|şirket\s+olarak\s+|sirket\s+olarak\s+|"
                r"firmay[ıi]\s+|şirketi\s+|sirketi\s+|güncel\s+firma\s+|yeni\s+firma\s+)+",
                "",
                cand,
                flags=re.IGNORECASE,
            ).strip(" ,;\"'“”")
            if cand and not is_forbidden_issuing_company(cand):
                return cand
        return None

    @staticmethod
    def _extract_project_mention(text: str) -> Optional[str]:
        raw = " ".join((text or "").strip().split())
        if not raw:
            return None
        proj = _extract_project_or_site(raw) or _extract_project_from_text(raw)
        if proj:
            proj = re.sub(
                r"^(?:proje\s+olarak\s+|şantiye\s+olarak\s+|santiye\s+olarak\s+|proje\s*[:\-]\s*|şantiye\s*[:\-]\s*)+",
                "",
                proj,
                flags=re.IGNORECASE,
            ).strip(" ,;\"'“”")
        return proj

    def _find_named_docs_in_text(
        self,
        text: str,
        indexed_docs: Optional[Sequence[dict[str, Any]]] = None,
    ) -> list[dict[str, Any]]:
        if not (text or "").strip():
            return []
        if indexed_docs is None:
            if self.catalog is None:
                return []
            docs = [
                d for d in self.catalog.get_all_documents()
                if d.get("is_indexed") == 1 and not d.get("is_deleted")
            ]
        else:
            docs = list(indexed_docs)
        if not docs:
            return []
        norm_q = normalize_turkish(text.lower())
        q_words = set(re.findall(r"[a-z0-9]+", norm_q))
        generic = {
            "belge", "belgesi", "dosya", "dosyasi", "rapor", "raporu",
            "sozlesme", "sozlesmesi", "ornek", "ozet", "ozeti", "kayit",
            "teknik", "genel", "ticaret", "hakkinda", "tarih", "tarihli",
        }
        matched: list[tuple[float, dict[str, Any]]] = []
        for d in docs:
            fname = str(d.get("file_name") or "")
            norm_fname = normalize_turkish(fname.lower()).strip()
            if norm_fname and re.search(rf"(?<![a-z0-9]){re.escape(norm_fname)}(?![a-z0-9])", norm_q):
                matched.append((10.0, d))
                continue
            stem = fname.rsplit(".", 1)[0]
            norm_stem = normalize_turkish(stem.lower()).strip()
            stem_spaced = " ".join(re.split(r"[_\-\s]+", norm_stem)).strip()
            tokens = [
                t for t in re.split(r"[^a-z0-9]+", norm_stem)
                if len(t) >= 4 and not t.isdigit() and t not in generic
            ]
            if (
                len(norm_stem) >= 6
                and norm_stem not in generic
                and re.search(rf"(?<![a-z0-9]){re.escape(norm_stem)}(?![a-z0-9])", norm_q)
            ):
                matched.append((8.0, d))
                continue
            if (
                len(tokens) >= 2
                and len(stem_spaced) >= 10
                and re.search(rf"(?<![a-z0-9]){re.escape(stem_spaced)}(?![a-z0-9])", norm_q)
            ):
                matched.append((7.5, d))
                continue
            if len(tokens) >= 3:
                exact_hits = sum(1 for tok in tokens if tok in q_words)
                ratio = exact_hits / len(tokens)
                if exact_hits >= 3 and ratio >= 0.75:
                    matched.append((4.0 + ratio, d))
        matched.sort(key=lambda item: item[0], reverse=True)
        if any(sc >= 7.5 for sc, _ in matched):
            matched = [(sc, d) for sc, d in matched if sc >= 7.5]
        elif matched:
            matched = matched[:2]
        return [
            {
                "doc_id": int(d["id"]),
                "file_name": str(d["file_name"]),
                "version_id": None,
            }
            for _, d in matched
        ]

    @staticmethod
    def _merge_file_entry(pool: list[dict[str, Any]], entry: dict[str, Any]) -> None:
        did = entry.get("doc_id")
        if did is None:
            return
        try:
            doc_id = int(did)
        except (TypeError, ValueError):
            return
        fname = str(entry.get("file_name") or "").strip()
        fpath = str(entry.get("file_path") or "").strip()
        ver_id = entry.get("version_id")
        for existing in pool:
            if existing["doc_id"] == doc_id:
                if not existing.get("file_name") and fname:
                    existing["file_name"] = fname
                if not existing.get("file_path") and fpath:
                    existing["file_path"] = fpath
                if existing.get("version_id") is None and ver_id is not None:
                    existing["version_id"] = ver_id
                return
        item_d: dict[str, Any] = {"doc_id": doc_id, "file_name": fname or f"Belge #{doc_id}", "version_id": ver_id}
        if fpath:
            item_d["file_path"] = fpath
        pool.append(item_d)

    @staticmethod
    def _parse_numbered_list_items(content: str) -> dict[int, dict[str, Any]]:
        """Asistan yanıtındaki numaralı liste veya tablo maddelerini (1., 2., ..., 5.) ayrıştırır."""
        items: dict[int, dict[str, Any]] = {}
        if not content or not str(content).strip():
            return items
        lines = str(content).replace("\r\n", "\n").splitlines()
        cur_num: Optional[int] = None
        cur_lines: list[str] = []

        def _extract_doc_ids(raw_seg: str) -> list[int]:
            found: list[int] = []
            for m_did in re.finditer(r"\bdoc_id\s*[=:]\s*(\d+(?:\s*,\s*\d+)*)", raw_seg, flags=re.IGNORECASE):
                for d_tok in m_did.group(1).split(","):
                    d_tok = d_tok.strip()
                    if d_tok.isdigit():
                        found.append(int(d_tok))
            return list(dict.fromkeys(found))

        def _flush() -> None:
            nonlocal cur_num, cur_lines
            if cur_num is None or not cur_lines:
                cur_num = None
                cur_lines = []
                return
            full_raw = "\n".join(cur_lines).strip()
            first_ln = cur_lines[0].strip()
            title = ""
            m_bold = re.match(r"^\*\*([^*\n]{2,120})\*\*", first_ln)
            if m_bold:
                title = m_bold.group(1).strip()
            if not title:
                cleaned = re.sub(r"[*_`]", "", first_ln).strip()
                title = re.split(r"\s*(?:\(|:|—|–|\[|\|)\s*", cleaned, maxsplit=1)[0].strip(" .,-;:")
            if not title:
                title = re.sub(r"[*_`]", "", first_ln)[:80].strip()
            items[cur_num] = {
                "index": cur_num,
                "title": title,
                "raw_text": full_raw,
                "doc_ids": _extract_doc_ids(full_raw),
            }
            cur_num = None
            cur_lines = []

        for ln in lines:
            m_num = re.match(r"^\s*(?:[-*•]\s*)?(?:#{1,6}\s*)?(?:\*{1,2})?(\d{1,2})[.)]\s+(.+)$", ln)
            m_tbl = None if m_num else re.match(r"^\s*\|\s*(\d{1,2})\s*\|\s*([^|\n]+?)\s*\|(.*)$", ln)
            if m_num:
                _flush()
                cur_num = int(m_num.group(1))
                cur_lines = [m_num.group(2).strip()]
            elif m_tbl:
                _flush()
                num_v = int(m_tbl.group(1))
                c_title = re.sub(r"[*_`]", "", m_tbl.group(2)).strip()
                rest_c = re.sub(r"[*_`]", "", m_tbl.group(3)).strip()
                items[num_v] = {
                    "index": num_v,
                    "title": c_title,
                    "raw_text": f"{c_title} {rest_c}".strip(),
                    "doc_ids": _extract_doc_ids(ln),
                }
            elif cur_num is not None:
                if not ln.strip():
                    _flush()
                elif ln.startswith(("  ", "\t", "- ", "* ")):
                    cur_lines.append(ln.strip())
                else:
                    _flush()
        _flush()
        return items

    @staticmethod
    def _extract_ordinal_item_ref(norm_q: str) -> Optional[int]:
        """'5. maddedeki şantiye' gibi numaralı liste/madde sıra referansını çıkarır."""
        if not norm_q:
            return None
        for pat in _ORDINAL_LIST_REF_PATTERNS:
            m = pat.search(norm_q)
            if m:
                raw_tok = m.group(1).strip().lower()
                if raw_tok.isdigit():
                    val = int(raw_tok)
                    if 1 <= val <= 50:
                        return val
                elif raw_tok in _ORDINAL_ITEM_WORD_MAP:
                    return _ORDINAL_ITEM_WORD_MAP[raw_tok]
        return None

    @staticmethod
    def _is_substantive_draft_message(content: str, file_exports: Sequence[dict[str, Any]] = ()) -> bool:
        """Bir asistan mesajının düzenlenebilir/PDF yapılabilir bir yazı veya belge taslağı olup olmadığını belirler."""
        clean = (content or "").strip()
        if not clean:
            return False
        norm = normalize_turkish(clean.lower())
        if any(
            skip in norm
            for skip in (
                "asagidaki soru kartindan",
                "bu belge icin hangi kaynagi kullanalim",
                "eksik veya belirsiz bilgi",
                "model yanit uretemedi",
                "gorev kullanici istegiyle iptal edildi",
                "dogrulama uyarisi",
                "yanit yayinlanmadi",
            )
        ):
            return False
        if file_exports:
            return True
        paragraphs = _split_clean_paragraphs(clean)
        if len(paragraphs) >= 2:
            return True
        if "|" in clean and "---" in clean:
            return True
        if len(clean) >= 140 and len(clean.split()) >= 18:
            return True
        return False

    @staticmethod
    def _looks_like_new_document_request(norm_q: str) -> bool:
        """Sorgunun mevcut bir taslağı düzenlemek yerine yeni ve bağımsız bir belge/yazı üretimi
        isteyip istemediğini ayırt eder."""
        if not norm_q:
            return False
        has_followup_ref = any(
            k in norm_q
            for k in (
                "onceki",
                "ilk ",
                "son ",
                "mevcut",
                "bu yazi",
                "bu belge",
                "bu metin",
                "belgede",
                "yazida",
                "taslak",
                "taslag",
                "verdigin",
                "yazdigin",
                "yukaridaki",
                "az onceki",
                "paragraf",
                "tarihi kaldir",
                "guncel firma",
                "yeni firma",
                "duzelttigim firma",
                "tc si de",
                "tcsi de",
                "tc'si de",
                "kimlik numarasi da",
                "yer almali",
                "de olsun",
                "de bulunsun",
            )
        )
        if has_followup_ref:
            return False
        return bool(
            re.search(
                r"\b(?:atama|gorevlendirme|siparis|kontrol|ihtiyac|malzeme|tutanak|dilekce|teklif|sozlesme|bilgilendirme|rapor|yazi|belge|liste)\w*\s+(?:yaz|hazirla|olustur|duzenle|uret)\w*\b"
                r"|\biki\s+paragraflik\b.*?\b(?:yazi|metin)\b",
                norm_q,
            )
        )

    @staticmethod
    def _derive_draft_title(
        content: str,
        user_prompt: str = "",
        version_number: int = 1,
        file_exports: Sequence[dict[str, Any]] = (),
    ) -> str:
        """Taslak sürümü için okunabilir ve ayırt edici bir başlık üretir."""
        for line in (content or "").splitlines():
            s = line.strip()
            if s.startswith("#"):
                hdr = s.lstrip("#").strip()
                if hdr and len(hdr) <= 85:
                    return hdr
            m_konu = re.match(r"^konu\s*[:\-]\s*(.+)$", s, flags=re.IGNORECASE)
            if m_konu:
                return m_konu.group(1).strip()[:85]
        if file_exports:
            first_exp = file_exports[0] if isinstance(file_exports[0], dict) else {}
            fn = str(first_exp.get("file_name") or "").strip()
            if fn:
                return fn
        up_clean = " ".join((user_prompt or "").split()).strip()
        if up_clean:
            return up_clean[:70] + ("…" if len(up_clean) > 70 else "")
        first_p = (_split_clean_paragraphs(content) or [content[:70]])[0]
        return f"Taslak v{version_number}: {first_p[:55]}…"

    def _build_sanitized_history(
        self,
        prior_messages: Sequence[dict[str, Any]],
        *,
        is_verification_query: bool = False,
    ) -> list[dict[str, str]]:
        """Önceki asistan yanıtını konuşma kaydı olarak korur; doğrulama sorularında sayısal iddiaların kanıt sanılmasını önler.

        Yerel kurum arşivinde T.C. kimlik numaraları maskelenmeden açık taşınır.
        """
        out: list[dict[str, str]] = []
        recent_slice = list(prior_messages)[-self.recent_window_messages :]
        used_chars = 0
        budgeted_reversed: list[dict[str, Any]] = []
        for msg in reversed(recent_slice):
            c_len = min(1400, len(str(msg.get("content") or "")))
            if budgeted_reversed and (used_chars + c_len) > self.recent_char_budget:
                break
            budgeted_reversed.append(msg)
            used_chars += c_len
        selected_recent = list(reversed(budgeted_reversed))

        for msg in selected_recent:
            msg_id = msg.get("id")
            role = str(msg.get("role") or "user").lower()
            raw_content = redact_tc_numbers_in_text(str(msg.get("content") or "").strip())
            id_tag = f"[msg_id={msg_id}] " if msg_id is not None else ""
            if role == "user":
                if raw_content:
                    out.append({"role": "user", "content": f"{id_tag}{raw_content[:1400]}"})
            else:
                cites = [
                    c for c in (msg.get("citations") or [])
                    if isinstance(c, dict) and (c.get("file_name") or c.get("doc_id"))
                ]
                def _fmt_cite_hist(c: dict[str, Any]) -> str:
                    parts_m = [f"doc_id={c.get('doc_id')}"]
                    if c.get("version_id") is not None:
                        parts_m.append(f"v={c.get('version_id')}")
                    c_fp = str(c.get("file_path") or "").strip()
                    if not c_fp and self.catalog is not None and c.get("doc_id") is not None:
                        try:
                            d_row_h = self.catalog.get_document_by_id(int(c["doc_id"]))
                            c_fp = str((d_row_h or {}).get("file_path") or "").strip()
                        except Exception:
                            c_fp = ""
                    folder_h = _extract_folder_path(c_fp, tail_parts=4) if c_fp else ""
                    if folder_h:
                        parts_m.append(f"klasör={folder_h}")
                    return f"{c.get('file_name') or 'Belge'} ({', '.join(parts_m)})"

                cite_desc = ", ".join(_fmt_cite_hist(c) for c in cites[:6])
                msg_cov_h = msg.get("coverage") if isinstance(msg.get("coverage"), dict) else {}
                msg_stat_h = str(msg.get("status") or "").strip().lower()
                ctx_info = (msg_cov_h.get("context_used") or {})
                filt_desc = ctx_info.get("active_filters") or {}
                meta_parts: list[str] = []
                is_unverified_hist = bool(
                    msg_stat_h in {"failed", "partial", "cancelled"}
                    or msg_cov_h.get("verified") is False
                    or str(msg_cov_h.get("response_tier") or "").strip().lower() in {"partial", "failed"}
                    or msg_cov_h.get("validation_rejected")
                )
                if cite_desc:
                    meta_parts.append(f"Dayanak belgeler: {cite_desc}")
                if is_unverified_hist:
                    meta_parts.append("Durum: DOĞRULANMAMIŞ/KISMİ TUR — bu turdaki belgeler doğrulanmış kaynak olarak devredilmedi")
                if filt_desc:
                    meta_parts.append(f"Önceki filtreler: {filt_desc}")
                meta_parts.append(
                    "Not: Önceki model yanıtı konuşma kaydıdır, özgün kanıt değildir; "
                    "her sayısal değer ve hüküm güncel arşiv araçlarıyla doğrulanmalıdır."
                )

                if is_verification_query:
                    # Doğrulama sorusunda önceki asistanın uydurma rakamı kanıt olarak sızmasın
                    safe_assistant_body = _redact_numeric_claims_for_verification(raw_content[:900])
                else:
                    safe_assistant_body = raw_content[:1200]

                if safe_assistant_body:
                    combined = (
                        f"{id_tag}[KAYITLI ASİSTAN YANITI (Düzenleme/Referans Kaydı)]: {safe_assistant_body}\n"
                        f"[DOĞRULAMA METAVERİSİ]: {' | '.join(meta_parts)}"
                    )
                else:
                    combined = f"{id_tag}{' | '.join(meta_parts)}"
                out.append({"role": "assistant", "content": combined})
        return out

    @staticmethod
    def _normalize_attachment_summaries(
        items: Optional[Sequence[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, raw in enumerate(items or (), start=1):
            if not isinstance(raw, dict):
                continue
            aid = str(raw.get("attachment_id") or raw.get("id") or "").strip()
            fname = str(raw.get("file_name") or "").strip()
            key = aid or f"name:{fname}:{idx}"
            if key in seen_ids:
                continue
            seen_ids.add(key)
            ext = str(raw.get("extension") or Path(fname).suffix.lower())
            if ext and not ext.startswith("."):
                ext = f".{ext}"
            out.append(
                {
                    "attachment_id": aid,
                    "id": aid,
                    "session_id": raw.get("session_id"),
                    "file_name": fname,
                    "extension": ext,
                    "sha256": str(raw.get("sha256") or ""),
                    "stored_path": str(raw.get("stored_path") or ""),
                    "preview": str(raw.get("preview") or ""),
                    "health_status": str(raw.get("health_status") or "healthy"),
                    "size_bytes": int(raw.get("size_bytes") or 0),
                    "page_or_sheet_count": int(raw.get("page_or_sheet_count") or 0),
                    "upload_order": int(raw.get("upload_order") or idx),
                    "created_at": str(raw.get("created_at") or ""),
                    "extracted_text": str(raw.get("extracted_text") or ""),
                }
            )
        return out

    def prepare(
        self,
        *,
        session_id: Optional[str],
        current_query: str,
        prior_messages: Optional[Sequence[dict[str, Any]]] = None,
        explicit_filters: Optional[dict[str, Any]] = None,
        resolve_archive_names: bool = True,
        current_attachments: Optional[Sequence[dict[str, Any]]] = None,
        session_attachments: Optional[Sequence[dict[str, Any]]] = None,
    ) -> PreparedConversationContext:
        active_edit_ctx: Optional[dict[str, Any]] = None
        loaded_session_atts: list[dict[str, Any]] = self._normalize_attachment_summaries(session_attachments)
        if self.catalog is not None and session_id:
            if hasattr(self.catalog, "get_chat_edit_context"):
                try:
                    active_edit_ctx = self.catalog.get_chat_edit_context(session_id)
                except Exception:
                    active_edit_ctx = None
            if not loaded_session_atts and hasattr(self.catalog, "list_session_chat_attachments"):
                try:
                    loaded_session_atts = self._normalize_attachment_summaries(
                        self.catalog.list_session_chat_attachments(session_id)
                    )
                except Exception:
                    loaded_session_atts = []
        norm_curr_atts = self._normalize_attachment_summaries(current_attachments)
        res = self._prepare_inner(
            session_id=session_id,
            current_query=current_query,
            prior_messages=prior_messages,
            explicit_filters=explicit_filters,
            resolve_archive_names=resolve_archive_names,
            current_attachments=norm_curr_atts,
            session_attachments=loaded_session_atts,
            active_edit_context=active_edit_ctx,
        )
        if active_edit_ctx is not None and res.active_workbook_edit is None:
            res.active_workbook_edit = active_edit_ctx
        if loaded_session_atts and not res.session_attachments:
            res.session_attachments = loaded_session_atts
        return res

    def _prepare_inner(
        self,
        *,
        session_id: Optional[str],
        current_query: str,
        prior_messages: Optional[Sequence[dict[str, Any]]] = None,
        explicit_filters: Optional[dict[str, Any]] = None,
        resolve_archive_names: bool = True,
        current_attachments: Optional[Sequence[dict[str, Any]]] = None,
        session_attachments: Optional[Sequence[dict[str, Any]]] = None,
        active_edit_context: Optional[dict[str, Any]] = None,
    ) -> PreparedConversationContext:
        raw_q = (current_query or "").strip()
        if not raw_q:
            return PreparedConversationContext(session_id=session_id, original_query="", resolved_query="")

        history: list[dict[str, Any]] = [dict(m) for m in (prior_messages or [])]
        if self.catalog is not None and session_id and not history:
            # Strict session scoping: load ALL messages of this session_id in chronological order
            history = self.catalog.get_session_context_messages(session_id, limit_messages=None)

        # Assign synthetic sequential turn IDs if caller passed in-memory messages without SQLite IDs
        for idx, msg in enumerate(history, start=1):
            if msg.get("id") is None:
                msg["id"] = idx

        session_db_drafts: list[dict[str, Any]] = []
        session_db_questions: list[dict[str, Any]] = []
        if self.catalog is not None and session_id:
            if hasattr(self.catalog, "list_session_document_drafts"):
                session_db_drafts = self.catalog.list_session_document_drafts(session_id)
            if hasattr(self.catalog, "list_session_document_questions"):
                session_db_questions = self.catalog.list_session_document_questions(session_id)

        indexed_docs: list[dict[str, Any]] = []
        if self.catalog is not None and resolve_archive_names:
            indexed_docs = [
                d for d in self.catalog.get_all_documents()
                if d.get("is_indexed") == 1 and not d.get("is_deleted")
            ]

        norm_q = normalize_turkish(raw_q.lower().replace("’", "'"))
        is_verification_query = any(m in norm_q for m in _ARCHIVE_REVERIFY_MARKERS)

        # ------------------------------------------------------------------
        # 1. Tam oturum geçmişini tarayarak varlık evrimini, taslak sürümlerini ve kart cevaplarını çıkar
        # ------------------------------------------------------------------
        session_files: list[dict[str, Any]] = []
        session_email_sources: list[dict[str, Any]] = []
        seen_email_keys: set[str] = set()
        read_documents_map: dict[int, dict[str, Any]] = {}
        last_turn_files: list[dict[str, Any]] = []
        prior_years: list[str] = []
        prior_codes: list[str] = []
        prior_roles: list[str] = []
        prior_user_topics: list[str] = []
        active_person_list: list[str] = []
        active_place: Optional[str] = None
        history_folder_hints: list[str] = []
        history_file_hints: list[str] = []
        user_location_corrections: list[dict[str, Any]] = []
        user_other_corrections: list[dict[str, Any]] = []

        user_messages: list[dict[str, Any]] = []
        assistant_messages: list[dict[str, Any]] = []
        draft_versions: list[dict[str, Any]] = []

        company_history: list[dict[str, Any]] = []
        project_history: list[dict[str, Any]] = []
        person_history: list[dict[str, Any]] = []
        case_history: list[dict[str, Any]] = []
        excluded_wrong_party_doc_ids: set[int] = set()
        preferences_state: dict[str, Any] = {}
        card_answers_summary: list[dict[str, Any]] = []
        open_questions_summary: list[dict[str, Any]] = []

        last_user_msg: Optional[dict[str, Any]] = None

        for msg in history:
            msg_id = int(msg["id"])
            role = str(msg.get("role") or "user").lower()
            raw_content = str(msg.get("content") or "").strip()
            safe_content = redact_tc_numbers_in_text(raw_content)
            if has_vault_sources(coverage=msg.get("coverage"), citations=msg.get("citations")):
                v_secrets: list[str] = []
                if self.catalog is not None:
                    try:
                        v_ids = extract_vault_entry_ids(coverage=msg.get("coverage"), citations=msg.get("citations"))
                        if v_ids:
                            v_secrets = PasswordVaultService(self.catalog).resolve_entry_secrets(v_ids)
                    except Exception:
                        v_secrets = []
                safe_content = redact_vault_secrets(safe_content, secrets=v_secrets)

            if role == "user":
                msg_raw_atts = [a for a in (msg.get("attachments") or []) if isinstance(a, dict)]
                user_entry = {
                    "message_id": msg_id,
                    "role": "user",
                    "content": safe_content,
                    "attachments": self._normalize_attachment_summaries(msg_raw_atts) if msg_raw_atts else [],
                    "created_at": msg.get("created_at"),
                    "status": str(msg.get("status") or "").strip().lower(),
                }
                user_messages.append(user_entry)
                last_user_msg = user_entry

                u_norm = normalize_turkish(safe_content.lower().replace("’", "'"))
                u_time_flags = _SHARED_PLANNER._detect_output_constraints(safe_content, u_norm)
                u_is_clock = bool(u_time_flags.get("is_current_time_query") and not u_time_flags.get("is_document_date_query"))

                if not u_is_clock:
                    for y in self._extract_years(safe_content):
                        if y not in prior_years:
                            prior_years.append(y)
                    for c in self._extract_codes(safe_content):
                        if c not in prior_codes:
                            prior_codes.append(c)
                    rf = self._extract_role_filter(safe_content)
                    if rf and rf not in prior_roles:
                        prior_roles.append(rf)

                    u_loc_hints = self._extract_user_location_hints(safe_content)
                    for lh in u_loc_hints:
                        lh_entry = dict(lh)
                        lh_entry["message_id"] = msg_id
                        user_location_corrections.append(lh_entry)
                        lh_val = str(lh.get("value") or "").strip()
                        if lh_val:
                            if lh.get("hint_type") == "folder":
                                if lh_val not in history_folder_hints:
                                    history_folder_hints.append(lh_val)
                            else:
                                if lh_val not in history_file_hints:
                                    history_file_hints.append(lh_val)
                                if not lh.get("has_extension") and lh_val not in history_folder_hints:
                                    history_folder_hints.append(lh_val)

                    for u_corr in self._extract_user_corrections(safe_content):
                        uc_entry = dict(u_corr)
                        uc_entry["message_id"] = msg_id
                        user_other_corrections.append(uc_entry)

                    proj_cand = self._extract_project_mention(safe_content)
                    if proj_cand:
                        if not project_history or normalize_turkish(project_history[-1]["value"].lower()) != normalize_turkish(proj_cand.lower()):
                            project_history.append({"message_id": msg_id, "value": proj_cand})

                    comp_cand = self._extract_company_mention(
                        safe_content,
                        project_or_site=proj_cand or (project_history[-1]["value"] if project_history else None),
                    )
                    if comp_cand:
                        if not company_history or normalize_turkish(company_history[-1]["value"].lower()) != normalize_turkish(comp_cand.lower()):
                            company_history.append({"message_id": msg_id, "value": comp_cand})

                    case_ctx = _extract_case_person_and_context(safe_content)
                    raw_pers_cand = _extract_person_name(safe_content)
                    if raw_pers_cand and not _looks_like_explicit_person_entry(raw_pers_cand):
                        raw_pers_cand = None
                    case_pers_cand = case_ctx.get("person")
                    if case_pers_cand and not _looks_like_explicit_person_entry(str(case_pers_cand)):
                        case_pers_cand = None
                    pers_cand = raw_pers_cand or case_pers_cand
                    if pers_cand:
                        if not person_history or normalize_turkish(person_history[-1]["value"].lower()) != normalize_turkish(pers_cand.lower()):
                            person_history.append({"message_id": msg_id, "value": pers_cand})
                    if case_pers_cand or case_ctx.get("court") or case_ctx.get("docket_no"):
                        c_pers = pers_cand or (person_history[-1]["value"] if person_history else None)
                        if (
                            case_history
                            and c_pers
                            and case_history[-1].get("person")
                            and _names_match_folded(str(case_history[-1]["person"]), c_pers)
                        ):
                            if case_ctx.get("court") and not case_history[-1].get("court"):
                                case_history[-1]["court"] = case_ctx["court"]
                            if case_ctx.get("docket_no") and not case_history[-1].get("docket_no"):
                                case_history[-1]["docket_no"] = case_ctx["docket_no"]
                        else:
                            case_history.append({
                                "message_id": msg_id,
                                "person": c_pers,
                                "court": case_ctx.get("court"),
                                "docket_no": case_ctx.get("docket_no"),
                            })

                    # Kişi listesi ve yer/konu takibi + geçmişte konu değişimi sıfırlaması
                    u_pft = parse_explicit_person_field_request(raw_content) or parse_person_profile_request(
                        raw_content,
                        prior_messages=None,
                        resolved_persons=active_person_list or None,
                        allow_single=True,
                    )
                    if u_pft and u_pft.get("rows"):
                        new_plist = [
                            _format_display_person_name(str(r["person_name"]))
                            for r in u_pft["rows"]
                            if str(r.get("person_name") or "").strip()
                            and _looks_like_explicit_person_entry(str(r["person_name"]))
                        ]
                        if new_plist:
                            active_person_list = new_plist
                    elif not _PLACE_ANAPHORA_RE.search(u_norm):
                        t_ent, _, _ = _SHARED_PLANNER._extract_target_entity_and_qualifier(raw_content)
                        loc_hint_vals_u = {normalize_turkish(str(lh.get("value") or "").lower()) for lh in u_loc_hints}
                        if t_ent and not _looks_like_explicit_person_entry(t_ent) and normalize_turkish(t_ent.lower()) not in loc_hint_vals_u:
                            if _TOPIC_SHIFT_PREFIX_RE.match(u_norm) or (
                                active_place
                                and normalize_turkish(t_ent.lower()) != normalize_turkish(active_place.lower())
                            ):
                                last_turn_files = []
                                prior_roles = []
                                history_folder_hints = [
                                    str(lh.get("value") or "").strip()
                                    for lh in u_loc_hints
                                    if lh.get("value") and (lh.get("hint_type") == "folder" or not lh.get("has_extension"))
                                ]
                                history_file_hints = [
                                    str(lh.get("value") or "").strip()
                                    for lh in u_loc_hints
                                    if lh.get("value") and lh.get("hint_type") == "file"
                                ]
                            active_place = t_ent

                # Tercih güncellemeleri (son kullanıcı düzeltmesi eski tercihin önüne geçer)
                if re.search(r"\b(?:tarihsiz|tarih\s+ekleme\w*|tarih\s+satiri\s+olmasin|tarihi\s+kaldir\w*)\b", u_norm):
                    preferences_state["date_pref"] = {"value": "none", "message_id": msg_id}
                elif re.search(r"\b(?:bugunun\s+tarihi|bugun\s+tarihli)\b", u_norm):
                    preferences_state["date_pref"] = {"value": "today", "message_id": msg_id}
                if re.search(r"\b(?:imzasiz|imza\s+olmasin|imza\s+ekleme\w*)\b", u_norm):
                    preferences_state["include_signature"] = {"value": False, "message_id": msg_id}
                elif re.search(r"\b(?:imzali|imza\s+ekle\w*)\b", u_norm):
                    preferences_state["include_signature"] = {"value": True, "message_id": msg_id}
                if re.search(r"\b(?:resmi\s+uslup|resmi\s+dil|kurumsal\s+uslup)\b", u_norm):
                    preferences_state["tone"] = {"value": "formal", "message_id": msg_id}
                elif re.search(r"\b(?:sade\s+uslup|sade\s+dil)\b", u_norm):
                    preferences_state["tone"] = {"value": "plain", "message_id": msg_id}

                named_in_u = self._find_named_docs_in_text(safe_content, indexed_docs=indexed_docs)
                for d in named_in_u:
                    self._merge_file_entry(session_files, d)
                if named_in_u:
                    last_turn_files = list(named_in_u)
                if safe_content and not u_is_clock:
                    prior_user_topics.append(safe_content)
            else:
                file_exports = [
                    fe for fe in (msg.get("file_exports") or [])
                    if isinstance(fe, dict)
                ]
                has_cards = bool(msg.get("interactive_cards"))
                msg_status = str(msg.get("status") or "").strip().lower()
                asst_entry: dict[str, Any] = {
                    "message_id": msg_id,
                    "role": "assistant",
                    "content": safe_content,
                    "citations": [c for c in (msg.get("citations") or []) if isinstance(c, dict)],
                    "file_exports": file_exports,
                    "created_at": msg.get("created_at"),
                    "status": msg_status,
                    "has_cards": has_cards,
                }
                assistant_messages.append(asst_entry)

                # Taslak sürümü kaydı (soru kartı/netleştirme mesajları taslak sayılmaz)
                if (
                    not has_cards
                    and msg_status != "needs_clarification"
                    and self._is_substantive_draft_message(safe_content, file_exports=file_exports)
                ):
                    v_num = len(draft_versions) + 1
                    paragraphs = _split_clean_paragraphs(safe_content)
                    req_msg_id = last_user_msg["message_id"] if last_user_msg else None
                    req_text = last_user_msg["content"] if last_user_msg else ""
                    title = self._derive_draft_title(
                        safe_content,
                        user_prompt=req_text,
                        version_number=v_num,
                        file_exports=file_exports,
                    )
                    msg_cov = msg.get("coverage") if isinstance(msg.get("coverage"), dict) else {}
                    cov_doc_id = str(msg_cov.get("document_id") or "").strip() or None
                    draft_versions.append(
                        {
                            "version_number": v_num,
                            "version_tag": f"v{v_num}",
                            "message_id": msg_id,
                            "request_message_id": req_msg_id,
                            "request_text": req_text,
                            "document_id": cov_doc_id,
                            "title": title,
                            "content": safe_content,
                            "approved_markdown": None,
                            "approved_title": None,
                            "paragraphs": paragraphs,
                            "paragraph_count": len(paragraphs),
                            "file_exports": file_exports,
                            "citations": list(asst_entry["citations"]),
                        }
                    )

                # Kart durumları
                for card in msg.get("interactive_cards") or []:
                    if not isinstance(card, dict):
                        continue
                    c_status = str(card.get("status") or "pending")
                    if c_status == "pending":
                        open_questions_summary.append(
                            {
                                "question_id": card.get("question_id"),
                                "document_id": card.get("document_id"),
                                "field_id": card.get("field_id"),
                                "field_label": card.get("field_label"),
                                "message_id": msg_id,
                            }
                        )

                cites = [c for c in (msg.get("citations") or []) if isinstance(c, dict)]
                msg_cov_full = msg.get("coverage") if isinstance(msg.get("coverage"), dict) else {}
                cov_verified = msg_cov_full.get("verified")
                cov_tier = str(msg_cov_full.get("response_tier") or "").strip().lower()
                is_unverified_turn = bool(
                    msg_status in {"failed", "partial", "cancelled"}
                    or cov_verified is False
                    or cov_tier in {"partial", "failed"}
                    or msg_cov_full.get("validation_rejected")
                )
                turn_active_person = person_history[-1]["value"] if person_history else None
                turn_cited: list[dict[str, Any]] = []
                turn_has_wrong_party = False
                for c in cites:
                    if c.get("source_type") == "web":
                        continue
                    if c.get("source_type") == "email" or c.get("email_message_id") is not None:
                        if msg_status in {"failed", "cancelled"}:
                            continue
                        e_mid = c.get("email_message_id")
                        e_fn = str(c.get("file_name") or "").strip()
                        e_sender = str(c.get("sender") or "").strip()
                        e_subj = str(c.get("subject") or "").strip()
                        if not e_sender and "—" in e_fn:
                            e_sender = e_fn.split("—", 1)[0].strip()
                        if not e_subj and "—" in e_fn:
                            e_subj = e_fn.split("—", 1)[1].strip()
                        e_date = str(c.get("date") or c.get("sent_at") or "").strip()
                        if not e_date and c.get("section_title"):
                            m_dt = re.search(r"·\s*([^)]+)\)", str(c.get("section_title")))
                            if m_dt:
                                e_date = m_dt.group(1).strip()
                        e_key = f"email:{e_mid}" if e_mid is not None else f"email_fn:{e_fn}"
                        if e_key not in seen_email_keys:
                            seen_email_keys.add(e_key)
                            session_email_sources.append(
                                {
                                    "source_type": "email",
                                    "email_message_id": e_mid,
                                    "account_id": c.get("account_id"),
                                    "sender": e_sender,
                                    "subject": e_subj or e_fn,
                                    "date": e_date,
                                    "file_name": e_fn or f"{e_sender} — {e_subj}".strip(" —"),
                                    "file_path": str(c.get("file_path") or ""),
                                    "section_title": str(c.get("section_title") or ""),
                                    "excerpt": str(c.get("excerpt") or c.get("snippet") or "")[:500],
                                    "message_id": msg_id,
                                }
                            )
                        continue
                    if c.get("doc_id") is None:
                        continue
                    c_did = int(c["doc_id"])
                    c_fp = str(c.get("file_path") or c.get("folder_path") or "").strip()
                    if not c_fp and self.catalog is not None:
                        try:
                            d_lookup = self.catalog.get_document_by_id(c_did)
                            c_fp = str((d_lookup or {}).get("file_path") or "").strip()
                        except Exception:
                            c_fp = ""
                    dp = _extract_davalar_person_from_path(c_fp)
                    if dp and turn_active_person and not _names_match_folded(turn_active_person, dp):
                        excluded_wrong_party_doc_ids.add(c_did)
                        turn_has_wrong_party = True
                        continue
                    if is_unverified_turn:
                        continue
                    entry = {
                        "doc_id": c_did,
                        "file_name": str(c.get("file_name") or ""),
                        "file_path": c_fp,
                        "version_id": c.get("version_id"),
                    }
                    self._merge_file_entry(session_files, entry)
                    self._merge_file_entry(turn_cited, entry)
                if turn_cited:
                    last_turn_files = turn_cited
                if msg_status not in {"failed", "cancelled"} and not msg_cov_full.get("validation_rejected") and cov_verified is not False:
                    for dc in (msg_cov_full.get("document_coverage") or []):
                        if not isinstance(dc, dict) or dc.get("doc_id") is None:
                            continue
                        dc_did = int(dc["doc_id"])
                        if dc_did in excluded_wrong_party_doc_ids:
                            continue
                        dc_fp = str(dc.get("file_path") or "").strip()
                        if not dc_fp and self.catalog is not None:
                            try:
                                d_row_dc = self.catalog.get_document_by_id(dc_did)
                                dc_fp = str((d_row_dc or {}).get("file_path") or "").strip()
                            except Exception:
                                dc_fp = ""
                        dc_dp = _extract_davalar_person_from_path(dc_fp)
                        if dc_dp and turn_active_person and not _names_match_folded(turn_active_person, dc_dp):
                            excluded_wrong_party_doc_ids.add(dc_did)
                            continue
                        dc_total = int(dc.get("total_chars") or 0)
                        dc_cov = int(dc.get("covered_chars") or 0)
                        dc_ratio = float(dc.get("coverage_ratio") or 0.0)
                        if dc_ratio <= 0.0 and dc_total > 0 and dc_cov > 0:
                            dc_ratio = round(dc_cov / dc_total, 4)
                        dc_complete = bool(dc.get("is_complete_document")) or dc_ratio >= 0.999
                        if dc_complete or dc_ratio >= 0.9:
                            dc_topic = turn_active_person or active_place or (project_history[-1]["value"] if project_history else None)
                            prev_rd = read_documents_map.get(dc_did)
                            if prev_rd is None or dc_ratio >= float(prev_rd.get("coverage_ratio") or 0.0):
                                read_documents_map[dc_did] = {
                                    "doc_id": dc_did,
                                    "file_name": str(dc.get("file_name") or f"Belge #{dc_did}"),
                                    "file_path": dc_fp,
                                    "version_id": dc.get("version_id"),
                                    "coverage_ratio": round(dc_ratio, 4) if dc_ratio > 0 else (1.0 if dc_complete else 0.0),
                                    "is_complete_document": dc_complete,
                                    "message_id": msg_id,
                                    "topic_or_person": dc_topic,
                                }
                if turn_active_person and not turn_has_wrong_party and safe_content:
                    for asst_ln in re.split(r"(?<=[.!?])\s+|\n+", safe_content):
                        ln_f = normalize_turkish(asst_ln.lower())
                        if any(sk in ln_f for sk in ("ait degil", "ait olmadig", "farkli kisi", "farkli taraf")):
                            continue
                        if normalize_turkish(turn_active_person.lower()) in ln_f:
                            a_ctx = _extract_case_person_and_context(asst_ln)
                            if a_ctx.get("court") or a_ctx.get("docket_no"):
                                if case_history and case_history[-1].get("person") and _names_match_folded(str(case_history[-1]["person"]), turn_active_person):
                                    if a_ctx.get("court") and not case_history[-1].get("court"):
                                        case_history[-1]["court"] = a_ctx["court"]
                                    if a_ctx.get("docket_no") and not case_history[-1].get("docket_no"):
                                        case_history[-1]["docket_no"] = a_ctx["docket_no"]
                                else:
                                    case_history.append({
                                        "message_id": msg_id,
                                        "person": turn_active_person,
                                        "court": a_ctx.get("court"),
                                        "docket_no": a_ctx.get("docket_no"),
                                    })
                                break
                cov_ctx = msg_cov_full.get("context_used") or {}
                prev_filters = cov_ctx.get("active_filters") or {}
                if prev_filters.get("year") and str(prev_filters["year"]) not in prior_years:
                    prior_years.append(str(prev_filters["year"]))
                if prev_filters.get("role") and str(prev_filters["role"]) not in prior_roles:
                    prior_roles.append(str(prev_filters["role"]))
                if cov_ctx.get("topic_shifted"):
                    active_place = str(cov_ctx.get("active_place") or "").strip() or None
                elif cov_ctx.get("active_place"):
                    active_place = str(cov_ctx["active_place"]).strip() or active_place
                elif str(msg.get("meta") or "").startswith("Varlık Netleştirme · "):
                    meta_place = str(msg.get("meta") or "").split("·", 1)[-1].strip()
                    if meta_place:
                        active_place = meta_place
                # Asistan yanıtından sıradaki kişi listesini güncelle (coverage veya ### 1. Kişi Adı başlıkları)
                cov_persons = [
                    str(item.get("person_name") or "").strip()
                    for item in (msg_cov_full.get("person_coverage") or msg_cov_full.get("rows") or [])
                    if isinstance(item, dict)
                    and str(item.get("person_name") or "").strip()
                    and _looks_like_explicit_person_entry(str(item.get("person_name") or "").strip())
                ]
                if not cov_persons and safe_content:
                    prev_u_txt = str((last_user_msg or {}).get("content") or "")
                    list_ctx_norm = normalize_turkish(f"{prev_u_txt}\n{safe_content}".lower())
                    is_person_list_ctx = bool(_PERSON_LIST_CONTEXT_RE.search(list_ctx_norm))
                    h_numbered = re.findall(r"^\s*#{2,4}\s*\d+\.\s*([^\n]+)$", safe_content, flags=re.MULTILINE)
                    if len(h_numbered) >= 2:
                        num_persons = [
                            _format_display_person_name(hc.strip())
                            for hc in h_numbered
                            if _looks_like_explicit_person_entry(hc.strip())
                        ]
                        if len(num_persons) >= 2:
                            cov_persons = num_persons
                    if not cov_persons and is_person_list_ctx:
                        h_cands = re.findall(r"^\s*#{2,4}\s*(?:\d+\.\s*)?([^\n]+)$", safe_content, flags=re.MULTILINE)
                        cand_persons = [
                            _format_display_person_name(hc.strip())
                            for hc in h_cands
                            if _looks_like_explicit_person_entry(hc.strip())
                        ]
                        if len(cand_persons) >= 2:
                            cov_persons = cand_persons
                if cov_persons:
                    active_person_list = cov_persons

        # Soru kartlarına verilen yanıtları ve resmî belge taslaklarını aynı oturum bağlamına işle
        for q_row in session_db_questions:
            q_status = str(q_row.get("status") or "pending")
            q_doc_id = str(q_row.get("document_id") or "")
            q_field = str(q_row.get("field_id") or "")
            q_msg_id = q_row.get("message_id")
            if q_status == "answered":
                # Hassas alanlar (T.C.) asla ham kopyalanmaz; yalnızca maskeli gösterim ve document_id referansı tutulur
                disp_ans = redact_tc_numbers_in_text(str(q_row.get("display_answer") or ""))
                card_answers_summary.append(
                    {
                        "question_id": q_row.get("question_id"),
                        "document_id": q_doc_id,
                        "field_id": q_field,
                        "field_label": q_row.get("field_label"),
                        "display_answer": disp_ans,
                        "answered_source": q_row.get("answered_source"),
                        "is_sensitive": bool(q_row.get("is_sensitive")),
                        "authorized_draft_ref": f"draft:{q_doc_id}" if q_doc_id else None,
                        "message_id": q_msg_id,
                    }
                )
            elif q_status == "pending":
                if not any(oq.get("question_id") == q_row.get("question_id") for oq in open_questions_summary):
                    open_questions_summary.append(
                        {
                            "question_id": q_row.get("question_id"),
                            "document_id": q_doc_id,
                            "field_id": q_field,
                            "field_label": q_row.get("field_label"),
                            "message_id": q_msg_id,
                        }
                    )

        for d_row in session_db_drafts:
            d_id = str(d_row.get("document_id") or "")
            d_fields = dict(d_row.get("fields") or {})
            comp_val = str(d_fields.get("issuing_company") or "").strip()
            if comp_val and not is_forbidden_issuing_company(comp_val):
                if not company_history or normalize_turkish(company_history[-1]["value"].lower()) != normalize_turkish(comp_val.lower()):
                    company_history.append({"message_id": None, "document_id": d_id, "value": comp_val})
            proj_val = str(d_fields.get("project_or_site") or "").strip()
            if proj_val:
                if not project_history or normalize_turkish(project_history[-1]["value"].lower()) != normalize_turkish(proj_val.lower()):
                    project_history.append({"message_id": None, "document_id": d_id, "value": proj_val})
            pers_val = str(d_fields.get("assigned_person") or "").strip()
            if pers_val:
                if not person_history or normalize_turkish(person_history[-1]["value"].lower()) != normalize_turkish(pers_val.lower()):
                    person_history.append({"message_id": None, "document_id": d_id, "value": pers_val})
            for pref_key in ("language", "tone", "date_pref", "include_signature"):
                if d_fields.get(pref_key) is not None:
                    preferences_state[pref_key] = {
                        "value": d_fields[pref_key],
                        "document_id": d_id,
                    }
            # Yetkili taslakta T.C. kimlik numarası varsa açık olarak referansla
            if d_fields.get("tc_kimlik_no"):
                tc_open = redact_tc_numbers_in_text(str(d_fields.get("tc_kimlik_no"))).strip()
                preferences_state["tc_kimlik_ref"] = {
                    "authorized_document_id": d_id,
                    "value": tc_open,
                    "masked": tc_open,
                }
            # Eşleşen taslak sürümüne document_id, onaylı belge Markdown'ı, doğrulanmış alanlar ve provenance bağla
            has_completed_material = bool(d_fields.get("approved_markdown") or d_row.get("pdf_export"))
            matched_dv = next(
                (
                    dv
                    for dv in draft_versions
                    if dv.get("document_id") == d_id
                    or any(
                        isinstance(fe, dict) and fe.get("document_id") == d_id
                        for fe in (dv.get("file_exports") or [])
                    )
                ),
                None,
            )
            if matched_dv is None and has_completed_material:
                if (
                    draft_versions
                    and draft_versions[-1].get("document_id") is None
                    and (not d_row.get("pdf_export") or draft_versions[-1].get("file_exports"))
                ):
                    matched_dv = draft_versions[-1]
                    matched_dv["document_id"] = d_id
                else:
                    v_num = len(draft_versions) + 1
                    app_md = str(d_fields.get("approved_markdown") or "")
                    app_title = str(d_fields.get("approved_title") or d_fields.get("visible_title") or f"Belge v{v_num}")
                    matched_dv = {
                        "version_number": v_num,
                        "version_tag": f"v{v_num}",
                        "message_id": None,
                        "request_message_id": None,
                        "request_text": str(d_row.get("user_request") or ""),
                        "document_id": d_id,
                        "title": app_title,
                        "content": redact_tc_numbers_in_text(app_md),
                        "approved_markdown": app_md or None,
                        "approved_title": app_title or None,
                        "paragraphs": _split_clean_paragraphs(app_md),
                        "paragraph_count": len(_split_clean_paragraphs(app_md)),
                        "file_exports": [d_row["pdf_export"]] if isinstance(d_row.get("pdf_export"), dict) else [],
                        "citations": list(d_row.get("citations") or []),
                    }
                    draft_versions.append(matched_dv)
            if matched_dv is not None:
                if d_fields.get("approved_markdown"):
                    matched_dv["approved_markdown"] = str(d_fields["approved_markdown"])
                if d_fields.get("approved_title"):
                    matched_dv["approved_title"] = str(d_fields["approved_title"])
                    matched_dv["title"] = str(d_fields["approved_title"])
                matched_dv["draft_document_type"] = str(d_row.get("document_type") or "")
                matched_dv["has_revised_draft_markdown"] = bool(d_fields.get("revised_draft_markdown"))
                matched_dv["require_tc_kimlik"] = bool(d_row.get("require_tc_kimlik"))
                safe_draft_fields: dict[str, Any] = {}
                for fk, fv in d_fields.items():
                    if fk == "tc_kimlik_no":
                        safe_draft_fields[fk] = redact_tc_numbers_in_text(str(fv)) if fv else ""
                    elif isinstance(fv, str):
                        safe_draft_fields[fk] = redact_tc_numbers_in_text(fv)
                    else:
                        safe_draft_fields[fk] = fv
                matched_dv["draft_fields"] = safe_draft_fields
                raw_prov = d_row.get("provenance") or {}
                safe_prov: dict[str, Any] = {}
                if isinstance(raw_prov, dict):
                    for pk, pv in raw_prov.items():
                        if isinstance(pv, dict):
                            pv_copy = dict(pv)
                            if pk == "tc_kimlik_no" or pv_copy.get("is_sensitive"):
                                pv_copy["value"] = redact_tc_numbers_in_text(str(pv_copy.get("value") or ""))
                            safe_prov[pk] = pv_copy
                        else:
                            safe_prov[pk] = pv
                matched_dv["draft_provenance"] = safe_prov
                if not matched_dv.get("citations") and d_row.get("citations"):
                    matched_dv["citations"] = list(d_row.get("citations") or [])

        # Mevcut sorgu için kişi grubu/sıra zamiri ("Bu üç kişi", "birincisini") ve konu değişimi çözümü
        resolved_persons: list[str] = []
        ordinal_person_index: Optional[int] = None
        if active_person_list and not _NON_PERSON_ORDINAL_NOUN_RE.search(norm_q):
            for ord_pat, ord_idx in _ORDINAL_PERSON_PATTERNS:
                if ord_pat.search(norm_q):
                    if -len(active_person_list) <= ord_idx < len(active_person_list):
                        resolved_persons = [active_person_list[ord_idx]]
                        ordinal_person_index = ord_idx if ord_idx >= 0 else (len(active_person_list) - 1)
                    break
            if not resolved_persons and _PERSON_GROUP_ANAPHORA_RE.search(norm_q):
                resolved_persons = list(active_person_list)

        curr_time_flags = _SHARED_PLANNER._detect_output_constraints(raw_q, norm_q)
        is_curr_clock_turn = bool(
            curr_time_flags.get("is_current_time_query")
            and not curr_time_flags.get("is_document_date_query")
        )
        parsed_pft = (
            None
            if is_curr_clock_turn
            else (
                parse_explicit_person_field_request(raw_q)
                or parse_multi_person_profile_request(raw_q, prior_messages=history)
                or parse_person_profile_request(
                    raw_q,
                    prior_messages=history,
                    resolved_persons=resolved_persons or None,
                    allow_single=True,
                )
            )
        )
        if parsed_pft is not None and not resolved_persons:
            resolved_persons = [
                str(r.get("person_name") or "").strip()
                for r in (parsed_pft.get("rows") or [])
                if str(r.get("person_name") or "").strip()
            ]

        curr_location_hints: list[dict[str, Any]] = []
        curr_corrections: list[dict[str, Any]] = []
        if not is_curr_clock_turn:
            for lh in self._extract_user_location_hints(raw_q):
                lh_entry = dict(lh)
                lh_entry["message_id"] = "current"
                curr_location_hints.append(lh_entry)
            for uc in self._extract_user_corrections(raw_q):
                uc_entry = dict(uc)
                uc_entry["message_id"] = "current"
                curr_corrections.append(uc_entry)

        # Mevcut sorguda yeni bir firma düzeltmesi varsa kaydet (ancak "ilk mesajda hangi firmayı söylemiştim" veya açık kişi listesi değilse)
        is_meta_company_q = any(m in norm_q for m in _FIRST_USER_MSG_MARKERS + _CURRENT_COMPANY_QUESTION_MARKERS)
        curr_case_ctx = _extract_case_person_and_context(raw_q) if not is_curr_clock_turn else {"person": None, "court": None, "docket_no": None}
        if not is_meta_company_q and not is_curr_clock_turn and parsed_pft is None:
            if curr_case_ctx.get("person"):
                cp = str(curr_case_ctx["person"])
                if not person_history or normalize_turkish(person_history[-1]["value"].lower()) != normalize_turkish(cp.lower()):
                    person_history.append({"message_id": "current", "value": cp})
                if not resolved_persons:
                    resolved_persons = [cp]
            if curr_case_ctx.get("person") or curr_case_ctx.get("court") or curr_case_ctx.get("docket_no"):
                c_pers = curr_case_ctx.get("person") or (person_history[-1]["value"] if person_history else None)
                if case_history and c_pers and case_history[-1].get("person") and _names_match_folded(str(case_history[-1]["person"]), c_pers):
                    if curr_case_ctx.get("court"):
                        case_history[-1]["court"] = curr_case_ctx["court"]
                    if curr_case_ctx.get("docket_no"):
                        case_history[-1]["docket_no"] = curr_case_ctx["docket_no"]
                else:
                    case_history.append({
                        "message_id": "current",
                        "person": c_pers,
                        "court": curr_case_ctx.get("court"),
                        "docket_no": curr_case_ctx.get("docket_no"),
                    })
            curr_proj_mention = self._extract_project_mention(raw_q)
            if curr_proj_mention:
                if not project_history or normalize_turkish(project_history[-1]["value"].lower()) != normalize_turkish(curr_proj_mention.lower()):
                    project_history.append({"message_id": "current", "value": curr_proj_mention})
            curr_comp_mention = self._extract_company_mention(
                raw_q,
                project_or_site=curr_proj_mention or (project_history[-1]["value"] if project_history else None),
            )
            if curr_comp_mention:
                if not company_history or normalize_turkish(company_history[-1]["value"].lower()) != normalize_turkish(curr_comp_mention.lower()):
                    company_history.append({"message_id": "current", "value": curr_comp_mention})

        initial_company = company_history[0]["value"] if company_history else None
        current_company = company_history[-1]["value"] if company_history else None
        initial_project = project_history[0]["value"] if project_history else None
        current_project = project_history[-1]["value"] if project_history else None
        active_person_val = (
            resolved_persons[0]
            if resolved_persons
            else (person_history[-1]["value"] if person_history else None)
        )
        active_case_val = dict(case_history[-1]) if case_history else None

        # ------------------------------------------------------------------
        # 2. Yapılandırılmış Oturum Özeti (`session_summary`) — özgün mesaj kimliklerine bağlı
        # ------------------------------------------------------------------
        recent_ids = {int(m["id"]) for m in history[-self.recent_window_messages :]}
        older_messages = [m for m in history if int(m["id"]) not in recent_ids]

        initial_request_summary: Optional[dict[str, Any]] = None
        if user_messages:
            first_u = user_messages[0]
            initial_request_summary = {
                "message_id": first_u["message_id"],
                "text_preview": first_u["content"][:280],
                "initial_company": initial_company,
                "initial_project": initial_project,
            }

        corrections_list: list[dict[str, Any]] = []
        if len(company_history) >= 2:
            for prev_c, next_c in zip(company_history[:-1], company_history[1:]):
                corrections_list.append(
                    {
                        "field": "company_name",
                        "from": prev_c["value"],
                        "from_message_id": prev_c.get("message_id"),
                        "to": next_c["value"],
                        "to_message_id": next_c.get("message_id"),
                    }
                )
        if len(project_history) >= 2:
            for prev_p, next_p in zip(project_history[:-1], project_history[1:]):
                corrections_list.append(
                    {
                        "field": "project_name",
                        "from": prev_p["value"],
                        "from_message_id": prev_p.get("message_id"),
                        "to": next_p["value"],
                        "to_message_id": next_p.get("message_id"),
                    }
                )
        corrections_list.extend(user_location_corrections)
        corrections_list.extend(user_other_corrections)
        corrections_list.extend(curr_location_hints)
        corrections_list.extend(curr_corrections)

        read_documents_list = [
            {
                "doc_id": rd["doc_id"],
                "file_name": rd["file_name"],
                "coverage_ratio": rd["coverage_ratio"],
                "is_complete_document": rd["is_complete_document"],
                "message_id": rd["message_id"],
                "topic_or_person": rd.get("topic_or_person"),
            }
            for rd in read_documents_map.values()
        ]
        selected_sources_list: list[dict[str, Any]] = [
            {
                "doc_id": sf["doc_id"],
                "file_name": sf["file_name"],
                "file_path": sf.get("file_path") or "",
                "version_id": sf.get("version_id"),
            }
            for sf in session_files
        ]
        for es in session_email_sources:
            selected_sources_list.append(
                {
                    "source_type": "email",
                    "email_message_id": es.get("email_message_id"),
                    "sender": es.get("sender"),
                    "subject": es.get("subject"),
                    "date": es.get("date"),
                    "file_name": es.get("file_name"),
                }
            )

        session_summary: dict[str, Any] = {
            "session_id": session_id,
            "total_messages": len(history),
            "older_messages_count": len(older_messages),
            "recent_window_message_ids": sorted(recent_ids),
            "initial_request": initial_request_summary,
            "entities": {
                "initial_company": initial_company,
                "current_company": current_company,
                "company_history": company_history,
                "initial_project": initial_project,
                "current_project": current_project,
                "project_history": project_history,
                "person_history": person_history,
                "active_person": active_person_val,
                "case_history": case_history,
                "active_case": active_case_val,
                "active_person_list": active_person_list,
                "resolved_persons": resolved_persons,
                "current_place": active_place,
            },
            "preferences": preferences_state,
            "corrections": corrections_list,
            "selected_sources": selected_sources_list,
            "email_sources": list(session_email_sources),
            "read_documents": read_documents_list,
            "card_answers": card_answers_summary,
            "draft_versions": [
                {
                    "version_number": dv["version_number"],
                    "version_tag": dv["version_tag"],
                    "message_id": dv["message_id"],
                    "request_message_id": dv["request_message_id"],
                    "document_id": dv["document_id"],
                    "title": dv["title"],
                    "paragraph_count": dv["paragraph_count"],
                }
                for dv in draft_versions
            ],
            "open_questions": open_questions_summary,
        }

        if parsed_pft is not None:
            explicit_doc_ids = list(dict.fromkeys(int(x) for x in (parsed_pft.get("explicit_doc_ids") or []) if x is not None))
            explicit_target_docs: list[dict[str, Any]] = []
            seen_exp_ids: set[int] = set()
            for did in explicit_doc_ids:
                if self.catalog is not None:
                    d_row = self.catalog.get_document_by_id(did)
                    if d_row and not d_row.get("is_deleted"):
                        seen_exp_ids.add(did)
                        explicit_target_docs.append({
                            "doc_id": did,
                            "file_name": str(d_row.get("file_name") or f"Belge #{did}"),
                            "version_id": None,
                        })
            for nd in self._find_named_docs_in_text(raw_q, indexed_docs=indexed_docs):
                if nd["doc_id"] not in seen_exp_ids:
                    seen_exp_ids.add(nd["doc_id"])
                    explicit_target_docs.append(nd)

            overridden_filters_pft: dict[str, Any] = {}
            if session_files:
                overridden_filters_pft["documents"] = {
                    "from": [sf["file_name"] for sf in session_files],
                    "to": [td["file_name"] for td in explicit_target_docs] or [f"doc_id={x}" for x in explicit_doc_ids],
                }
            if current_company:
                overridden_filters_pft["company_name"] = {"from": current_company, "to": None}
            if current_project:
                overridden_filters_pft["project_name"] = {"from": current_project, "to": None}
            if prior_years:
                overridden_filters_pft["year"] = {"from": prior_years[-1], "to": "row_local_dates"}
            if prior_roles:
                overridden_filters_pft["role"] = {"from": prior_roles[-1], "to": None}

            pft_row_names = [
                str(r.get("person_name") or "").strip()
                for r in (parsed_pft.get("rows") or [])
                if str(r.get("person_name") or "").strip()
            ]
            resolved_q_pft = raw_q
            if pft_row_names and not any(normalize_turkish(pn.lower()) in norm_q for pn in pft_row_names):
                resolved_q_pft = f"{', '.join(pft_row_names)} — {raw_q}"

            sanitized_hist_pft = self._build_sanitized_history(history, is_verification_query=False)
            active_filters_pft: dict[str, Any] = dict(explicit_filters or {})
            context_used_pft = {
                "session_id": session_id,
                "applied": True,
                "explicit_scope": True,
                "explicit_person_count": len(parsed_pft.get("rows") or []),
                "explicit_doc_ids": explicit_doc_ids,
                "requested_field": parsed_pft.get("requested_field"),
                "output_format": parsed_pft.get("output_format"),
                "inherited_profile_style": bool(parsed_pft.get("inherited_from_followup")),
                "resolved_persons": pft_row_names,
                "ordinal_person_index": ordinal_person_index,
                "active_place": active_place,
                "used_sources": ["explicit_person_field_list"] + ([f"resolved_persons={len(pft_row_names)}"] if pft_row_names else []),
                "resolved_query": resolved_q_pft,
                "target_doc_ids": [d["doc_id"] for d in explicit_target_docs],
                "target_file_names": [d["file_name"] for d in explicit_target_docs],
                "active_filters": active_filters_pft,
                "overridden_filters": overridden_filters_pft,
                "used_prior_turns": len(history),
                "needs_clarification": False,
                "requires_archive_reverification": False,
                "referenced_message_ids": [],
                "target_draft_version": None,
                "target_draft_message_id": None,
                "edit_instructions": None,
                "session_summary": session_summary,
            }
            return PreparedConversationContext(
                session_id=session_id,
                original_query=raw_q,
                resolved_query=resolved_q_pft,
                prior_doc_ids=[d["doc_id"] for d in session_files],
                prior_files=session_files,
                target_doc_ids=[d["doc_id"] for d in explicit_target_docs],
                target_file_names=[d["file_name"] for d in explicit_target_docs],
                excluded_doc_ids=[],
                resolved_entities=pft_row_names,
                resolved_years=[],
                active_filters=active_filters_pft,
                context_used=context_used_pft,
                needs_clarification=False,
                clarification_question=None,
                sanitized_history=sanitized_hist_pft,
                session_summary=session_summary,
                referenced_messages=[],
                draft_versions=draft_versions,
                target_draft=None,
            )

        # ------------------------------------------------------------------
        # 3. Özgün Mesaj ve Taslak Sürümü Doğrudan Geri Çağırma (`referenced_messages` & `target_draft`)
        # ------------------------------------------------------------------
        referenced_messages: list[dict[str, Any]] = []
        seen_ref_ids: set[int] = set()

        def _add_referenced_msg(m_dict: dict[str, Any], reason: str) -> None:
            mid = int(m_dict["message_id"])
            if mid in seen_ref_ids:
                return
            seen_ref_ids.add(mid)
            referenced_messages.append(
                {
                    "message_id": mid,
                    "role": m_dict["role"],
                    "content": redact_tc_numbers_in_text(str(m_dict.get("content") or "")),
                    "reason": reason,
                }
            )

        wants_first_user_msg = any(m in norm_q for m in _FIRST_USER_MSG_MARKERS)
        wants_first_draft = any(m in norm_q for m in _FIRST_DRAFT_MARKERS)
        wants_prior_assistant_recall = any(m in norm_q for m in _PRIOR_ASSISTANT_RECALL_MARKERS)
        wants_current_company_q = any(m in norm_q for m in _CURRENT_COMPANY_QUESTION_MARKERS)

        tc_pref_wants, tc_pref_suppress = detect_tc_preference(raw_q)
        has_new_doc_intent = self._looks_like_new_document_request(norm_q)
        wants_prior_reply_pdf = (not has_new_doc_intent) and (
            any(m in norm_q for m in _PRIOR_REPLY_PDF_MARKERS)
            or (
                any(k in norm_q for k in ("pdf olarak ver", "pdf olarak kaydet", "pdf olarak hazirla"))
                and any(
                    cue in norm_q
                    for cue in (
                        "verdigin",
                        "yazdigin",
                        "bunu",
                        "yanit",
                        "cevab",
                        "metn",
                        "yaziyi",
                        "taslag",
                        "iste",
                    )
                )
            )
        )
        wants_tc_draft_followup = (
            (tc_pref_wants or tc_pref_suppress)
            and not has_new_doc_intent
            and bool(
                draft_versions
                or any(
                    bool((d.get("fields") or {}).get("approved_markdown") or d.get("pdf_export"))
                    for d in session_db_drafts
                )
            )
        )
        wants_draft_edit_or_export = (
            any(m in norm_q for m in _DRAFT_EDIT_OR_EXPORT_MARKERS)
            or wants_prior_reply_pdf
            or wants_tc_draft_followup
        )

        if wants_first_user_msg and user_messages:
            _add_referenced_msg(user_messages[0], reason="first_user_message")
            # İlk kullanıcı mesajına karşılık gelen ilk asistan yanıtını da bağlama ekle
            first_u_id = user_messages[0]["message_id"]
            for am in assistant_messages:
                if am["message_id"] > first_u_id:
                    _add_referenced_msg(am, reason="first_assistant_response")
                    break

        if wants_first_draft:
            if draft_versions:
                first_dv = draft_versions[0]
                if first_dv.get("message_id") is not None:
                    _add_referenced_msg(
                        {
                            "message_id": first_dv["message_id"],
                            "role": "assistant",
                            "content": first_dv["content"],
                        },
                        reason="first_draft_version_v1",
                    )
                if user_messages:
                    _add_referenced_msg(user_messages[0], reason="first_user_message")
            elif assistant_messages:
                _add_referenced_msg(assistant_messages[0], reason="first_assistant_response")

        if wants_prior_assistant_recall and assistant_messages:
            if wants_first_draft:
                _add_referenced_msg(assistant_messages[0], reason="first_assistant_response")
            else:
                _add_referenced_msg(assistant_messages[-1], reason="latest_assistant_response")

        if curr_corrections and assistant_messages:
            _add_referenced_msg(assistant_messages[-1], reason="corrected_assistant_response")

        unanswered_prior_msg: Optional[dict[str, Any]] = None
        unanswered_prior_summary: Optional[dict[str, Any]] = None
        if not is_curr_clock_turn and self._is_action_ack_followup(raw_q) and user_messages:
            last_asst_id = int(assistant_messages[-1]["message_id"]) if assistant_messages else 0
            has_unanswered_user = int(user_messages[-1]["message_id"]) > last_asst_id
            asst_waiting_action = bool(
                assistant_messages
                and (
                    assistant_messages[-1].get("status") in {"partial", "failed", "needs_clarification"}
                    or assistant_messages[-1].get("has_cards")
                    or bool(open_questions_summary)
                    or bool(
                        re.search(
                            r"\b(?:kapat\w*|kilid\w*|onay\w*|hazir\s+olunca|tekrar\s+dene\w*|dosya\s+acik|salt\s+okunur)\b",
                            normalize_turkish(str(assistant_messages[-1].get("content") or "").lower()),
                        )
                    )
                )
            )
            if has_unanswered_user or asst_waiting_action:
                cand_u: Optional[dict[str, Any]] = None
                for um in reversed(user_messages):
                    if has_unanswered_user and int(um["message_id"]) <= last_asst_id:
                        break
                    if not self._is_action_ack_followup(str(um.get("content") or "")):
                        cand_u = um
                        break
                if cand_u is None:
                    cand_u = user_messages[-1]
                unanswered_prior_msg = cand_u
                _add_referenced_msg(
                    cand_u,
                    reason="unanswered_prior_user_message" if has_unanswered_user else "pending_action_user_message",
                )
                unanswered_prior_summary = {
                    "message_id": cand_u["message_id"],
                    "content": cand_u["content"],
                    "status_note": raw_q,
                    "attachments": [
                        {
                            "attachment_id": a.get("attachment_id") or a.get("id"),
                            "file_name": a.get("file_name"),
                        }
                        for a in (cand_u.get("attachments") or [])
                        if isinstance(a, dict)
                    ],
                }
                session_summary["unanswered_prior_user_message"] = unanswered_prior_summary

        # Firma geçmişi soruluyorsa ilgili firma mesajlarını da özgün ID'siyle getir
        if (wants_first_user_msg or wants_current_company_q or "hangi firma" in norm_q) and company_history:
            first_c_mid = company_history[0].get("message_id")
            last_c_mid = company_history[-1].get("message_id")
            for um in user_messages:
                if um["message_id"] in {first_c_mid, last_c_mid}:
                    _add_referenced_msg(um, reason="company_declaration_message")

        # Hedef taslak sürümü çözümleme ("ilk yazdığın yazı..." vs "son taslak" vs belirsiz iki aday)
        target_draft: Optional[dict[str, Any]] = None
        edit_instructions: dict[str, Any] = {}

        if wants_first_draft and draft_versions:
            target_draft = dict(draft_versions[0])
        elif wants_draft_edit_or_export and draft_versions:
            if any(k in norm_q for k in ("ilk ", "birinci taslak", "1. taslak", "ilk yazdigin", "ilk taslak")):
                target_draft = dict(draft_versions[0])
            elif any(
                k in norm_q
                for k in (
                    "son ",
                    "ikinci taslak",
                    "2. taslak",
                    "son yazdigin",
                    "son taslak",
                    "verdigin yanit",
                    "verdigin cevab",
                    "verdigin cevap",
                    "yazdigin yanit",
                    "yazdigin cevab",
                    "yazdigin cevap",
                    "yazdigin met",
                    "son yanit",
                    "son cevab",
                    "son cevap",
                )
            ):
                target_draft = dict(draft_versions[-1])
            elif len(draft_versions) == 1:
                target_draft = dict(draft_versions[0])
            else:
                # Birden fazla taslak sürümü var: Kullanıcı başlık/konu/kişi/proje belirtti mi yoksa iki farklı bağımsız aday mı var?
                matched_by_topic: list[dict[str, Any]] = []
                for dv in draft_versions:
                    dv_fields = dv.get("draft_fields") or {}
                    search_blobs = [
                        str(dv.get("title") or ""),
                        str(dv_fields.get("assigned_person") or ""),
                        str(dv_fields.get("project_or_site") or ""),
                        str(dv_fields.get("issuing_company") or ""),
                    ]
                    dv_blob_norm = normalize_turkish(" ".join(search_blobs).lower())
                    dv_words = [
                        w
                        for w in re.findall(r"[a-z0-9]{4,}", dv_blob_norm)
                        if w not in {"taslak", "belge", "yazisi", "listesi", "raporu", "santiye", "santiyesi", "atama", "resmi"}
                    ]
                    if dv_words and any(re.search(rf"\b{re.escape(w)}", norm_q) for w in dv_words):
                        matched_by_topic.append(dv)
                if len(matched_by_topic) == 1:
                    target_draft = dict(matched_by_topic[0])
                else:
                    # İki farklı konulu taslak varsa ve en son mesaj hemen bir taslak değilse veya kullanıcı belirsiz "bunu PDF yap / tarihi kaldır" dediyse
                    distinct_titles: list[str] = []
                    distinct_candidates: list[dict[str, Any]] = []
                    for dv in draft_versions:
                        t_key = normalize_turkish(dv["title"].lower())
                        if t_key not in [normalize_turkish(x.lower()) for x in distinct_titles]:
                            distinct_titles.append(dv["title"])
                            distinct_candidates.append(dv)
                    # Eğer son asistan mesajı bir taslaksa ve sadece aynı belgenin ardışık revizyonuysa son sürümü seç;
                    # ancak konuşmada iki farklı makul aday taslak varsa ve soru hangisi olduğunu belirtmiyorsa netleştirme iste!
                    if len(distinct_candidates) >= 2 and not any(
                        k in norm_q
                        for k in (
                            "son ",
                            "onceki",
                            "yukaridaki",
                            "az onceki",
                            "verdigin yanit",
                            "verdigin cevab",
                            "verdigin cevap",
                            "yazdigin yanit",
                            "yazdigin cevab",
                            "yazdigin cevap",
                            "yazdigin met",
                            "son yanit",
                            "son cevab",
                            "son cevap",
                        )
                    ):
                        cand_labels = [
                            f"{c['version_tag']} ({c['title']})"
                            for c in distinct_candidates[:4]
                        ]
                        sanitized_hist = self._build_sanitized_history(
                            history,
                            is_verification_query=is_verification_query,
                        )
                        return PreparedConversationContext(
                            session_id=session_id,
                            original_query=raw_q,
                            resolved_query=raw_q,
                            prior_doc_ids=[d["doc_id"] for d in session_files],
                            prior_files=session_files,
                            needs_clarification=True,
                            clarification_question=(
                                f"Bu sohbette birden fazla belge/yazı taslağı bulunuyor: {', '.join(cand_labels)}. "
                                "Hangi taslak üzerinde işlem yapmamı istersiniz?"
                            ),
                            clarification_options=cand_labels,
                            context_used={
                                "session_id": session_id,
                                "applied": False,
                                "needs_clarification": True,
                                "reason": "ambiguous_target_draft",
                                "candidates": cand_labels,
                                "session_summary": session_summary,
                            },
                            sanitized_history=sanitized_hist,
                            session_summary=session_summary,
                            referenced_messages=referenced_messages,
                            draft_versions=draft_versions,
                            target_draft=None,
                        )
                    target_draft = dict(draft_versions[-1])
        elif wants_draft_edit_or_export and not draft_versions and assistant_messages:
            # Taslak eşiği (140 karakter / 18 kelime) altında kalan geçerli son asistan yanıtını PDF dönüştürme için hedefle
            for am in reversed(assistant_messages):
                am_content = str(am.get("content") or "").strip()
                am_norm = normalize_turkish(am_content.lower())
                if not am_content or am.get("has_cards") or am.get("status") == "needs_clarification":
                    continue
                if any(
                    bad in am_norm
                    for bad in (
                        "dogrulama uyarisi",
                        "yanit yayinlanmadi",
                        "model yanit uretemedi",
                        "gorev kullanici istegiyle iptal edildi",
                        "asagidaki soru kartindan",
                    )
                ):
                    continue
                am_paras = _split_clean_paragraphs(am_content)
                am_title = self._derive_draft_title(
                    am_content,
                    user_prompt=user_messages[-1]["content"] if user_messages else "",
                    version_number=1,
                    file_exports=am.get("file_exports") or (),
                )
                target_draft = {
                    "version_number": 1,
                    "version_tag": "v1",
                    "message_id": am["message_id"],
                    "request_message_id": user_messages[-1]["message_id"] if user_messages else None,
                    "request_text": user_messages[-1]["content"] if user_messages else "",
                    "document_id": None,
                    "title": am_title,
                    "content": am_content,
                    "approved_markdown": None,
                    "approved_title": None,
                    "paragraphs": am_paras,
                    "paragraph_count": len(am_paras),
                    "file_exports": list(am.get("file_exports") or []),
                    "citations": list(am.get("citations") or []),
                }
                break

        if target_draft is not None:
            if target_draft.get("message_id") is not None:
                _add_referenced_msg(
                    {
                        "message_id": target_draft["message_id"],
                        "role": "assistant",
                        "content": target_draft["content"],
                    },
                    reason=f"target_draft_{target_draft['version_tag']}",
                )
            # Düzenleme talimatlarını çözümle
            shorten_idx: Optional[int] = None
            if re.search(r"\b(?:birinci|1\.|ilk)\s+paragraf\w*\s+(?:kisalt\w*|ozetle\w*)", norm_q) or (
                "kisalt" in norm_q and re.search(r"\b(?:birinci|1\.|ilk)\s+paragraf", norm_q)
            ):
                shorten_idx = 0
            elif re.search(r"\b(?:ikinci|2\.)\s+paragraf\w*\s+(?:kisalt\w*|ozetle\w*)", norm_q) or (
                "kisalt" in norm_q and re.search(r"\b(?:ikinci|2\.)\s+paragraf", norm_q)
            ):
                shorten_idx = 1
            elif re.search(r"\b(?:ucuncu|3\.)\s+paragraf\w*\s+(?:kisalt\w*|ozetle\w*)", norm_q) or (
                "kisalt" in norm_q and re.search(r"\b(?:ucuncu|3\.)\s+paragraf", norm_q)
            ):
                shorten_idx = 2
            elif "son paragraf" in norm_q and "kisalt" in norm_q:
                shorten_idx = -1

            replace_explanation_paragraph = bool(
                re.search(
                    r"\b(?:aciklama|etki|degerlendirme|yorum)\s+paragraf\w*",
                    norm_q,
                )
            )
            replace_para_idx: Optional[int] = None
            if re.search(r"\b(?:degistir\w*|guncelle\w*|yeniden\s+yaz\w*|olarak\s+yaz\w*)\b", norm_q):
                if re.search(r"\b(?:birinci|1\.|ilk)\s+paragraf", norm_q):
                    replace_para_idx = 0
                elif re.search(r"\b(?:ikinci|2\.)\s+paragraf", norm_q):
                    replace_para_idx = 1
                elif re.search(r"\b(?:ucuncu|3\.)\s+paragraf", norm_q):
                    replace_para_idx = 2
                elif "son paragraf" in norm_q:
                    replace_para_idx = -1

            replacement_text: Optional[str] = None
            if replace_explanation_paragraph or replace_para_idx is not None:
                # 1) İki nokta üst üste sonrası açık yeni paragraf metni
                m_colon = re.search(
                    r"(?:değiştir\w*|degistir\w*|güncelle\w*|guncelle\w*|yeniden\s+yaz\w*|şöyle\s+yaz\w*|soyle\s+yaz\w*|şu\s+şekilde\s+(?:değiştir\w*|yaz\w*|güncelle\w*)|su\s+sekilde\s+(?:degistir\w*|yaz\w*|guncelle\w*))\s*:\s*(.+)$",
                    raw_q,
                    flags=re.IGNORECASE | re.DOTALL,
                )
                if m_colon:
                    cand_rep = m_colon.group(1).strip()
                else:
                    # 2) Tırnak içinde verilen yeni paragraf metni
                    m_quote = re.search(r'["“«]([^"”»]{15,})["”»]', raw_q)
                    cand_rep = m_quote.group(1).strip() if m_quote else ""
                if cand_rep:
                    # Sonundaki "PDF olarak kaydet / PDF yap" emirlerini temizle
                    cand_rep = re.sub(
                        r"[\s.,;]*(?:ve\s+)?(?:güncel\s+halini\s+|yeni\s+halini\s+|bunu\s+|tekrar\s+|yeniden\s+)?pdf(?:\s+olarak|\s+dosyası\s+olarak)?\s+(?:kaydet\w*|üret\w*|uret\w*|yap\w*|oluştur\w*|olustur\w*|çıkar\w*|cikar\w*)\.?$",
                        "",
                        cand_rep,
                        flags=re.IGNORECASE,
                    ).strip()
                    cand_rep = cand_rep.strip('"\'“”«» ').strip()
                    if len(cand_rep) >= 12:
                        replacement_text = cand_rep

            remove_date_only = bool(
                re.search(
                    r"\b(?:sadece\s+tarihi\s+kaldir\w*|yalnizca\s+tarihi\s+kaldir\w*|tarihi\s+kaldir\w*|tarih\s+satirini\s+kaldir\w*|tarihsiz\s+yap)\b",
                    norm_q,
                )
            )
            apply_current_company = bool(
                current_company
                and (
                    any(
                        k in norm_q
                        for k in (
                            "guncel firma",
                            "yeni firma",
                            "son firma",
                            "duzelttigim firma",
                            "guncellenen firma",
                        )
                    )
                    or (initial_company and current_company != initial_company)
                )
            )
            wants_pdf_out = bool("pdf" in norm_q)
            expand_draft = bool(
                re.search(
                    r"\b(?:genislet\w*|detaylandir\w*|ayrintilandir\w*|uzat\w*|daha\s+detayli|daha\s+ayrintili)\b",
                    norm_q,
                )
            )
            wants_tc_field, tc_suppressed = detect_tc_preference(raw_q)
            add_tc = bool(wants_tc_field and not tc_suppressed)
            suppress_tc = bool(tc_suppressed)
            target_person = (
                str((target_draft.get("draft_fields") or {}).get("assigned_person") or "").strip()
                or _extract_person_name(raw_q)
                or _extract_person_name(str(target_draft.get("content") or ""))
                or (person_history[-1]["value"] if person_history else None)
            )
            edit_instructions = {
                "target_version_number": target_draft["version_number"],
                "target_version_tag": target_draft["version_tag"],
                "target_message_id": target_draft["message_id"],
                "shorten_paragraph_index": shorten_idx,
                "replace_explanation_paragraph": replace_explanation_paragraph,
                "replace_paragraph_index": replace_para_idx,
                "replacement_text": replacement_text,
                "expand_draft": expand_draft,
                "add_tc": add_tc,
                "suppress_tc": suppress_tc,
                "target_person": target_person,
                "remove_date": remove_date_only,
                "apply_current_company": apply_current_company,
                "initial_company": initial_company,
                "current_company": current_company,
                "initial_project": initial_project,
                "current_project": current_project,
                "export_pdf": wants_pdf_out,
            }
            target_draft["edit_instructions"] = edit_instructions

        sanitized_hist = self._build_sanitized_history(
            history,
            is_verification_query=is_verification_query,
        )

        # ------------------------------------------------------------------
        # 4. Mevcut B07 Belge / Yıl / Rol / Yer / Saat Filtresi Çözümlemesi
        # ------------------------------------------------------------------
        curr_target_ent, _, _ = _SHARED_PLANNER._extract_target_entity_and_qualifier(raw_q)
        curr_loc_hint_vals = {
            normalize_turkish(str(lh.get("value") or "").lower())
            for lh in curr_location_hints
            if lh.get("value")
        }
        if curr_target_ent and (
            _looks_like_explicit_person_entry(curr_target_ent)
            or any(ext in curr_target_ent.lower() for ext in (".pdf", ".docx", ".xlsx", ".xls", ".xlsm", ".txt", ".md", ".csv"))
            or normalize_turkish(curr_target_ent.lower()) in curr_loc_hint_vals
            or bool(curr_corrections)
            or unanswered_prior_msg is not None
        ):
            curr_target_ent = None

        wants_place_followup = bool(
            _PLACE_ANAPHORA_RE.search(norm_q)
            and active_place
            and not _TOPIC_SHIFT_PREFIX_RE.match(norm_q)
            and not is_curr_clock_turn
        )
        curr_is_topic_shift = bool(_TOPIC_SHIFT_PREFIX_RE.match(norm_q))
        if (
            curr_target_ent
            and active_place
            and not wants_place_followup
            and normalize_turkish(curr_target_ent.lower()) != normalize_turkish(active_place.lower())
        ):
            curr_is_topic_shift = True

        resolved_list_item: Optional[dict[str, Any]] = None
        read_doc_ids_carried: list[int] = []
        email_source_ids_carried: list[Any] = []
        if is_curr_clock_turn:
            curr_active_place = None
            active_filters: dict[str, Any] = dict(explicit_filters or {})
            overridden_filters: dict[str, Any] = {}
            used_sources: list[str] = ["clock_isolation"]
            target_docs: list[dict[str, Any]] = []
            target_attachments: list[dict[str, Any]] = []
            inherited_retry_query: Optional[str] = None
            excluded_doc_ids: list[int] = []
            resolved_years: list[str] = []
            curr_codes: list[str] = []
            resolved_query = raw_q
            if session_files or prior_roles or active_place:
                overridden_filters["clock_turn_reset"] = True
        else:
            if curr_target_ent and not wants_place_followup:
                curr_active_place = curr_target_ent
            elif wants_place_followup:
                curr_active_place = active_place
            elif curr_is_topic_shift:
                curr_active_place = None
            else:
                curr_active_place = active_place

            if curr_is_topic_shift:
                last_turn_files = []
                prior_roles = []
                prior_years = []
                prior_codes = []
                prior_user_topics = []
                history_folder_hints = []
                history_file_hints = []

            session_summary["entities"]["current_place"] = curr_active_place

            curr_years = self._extract_years(raw_q)
            curr_codes = self._extract_codes(raw_q)
            curr_role = self._extract_role_filter(raw_q)
            curr_named_docs = self._find_named_docs_in_text(raw_q, indexed_docs=indexed_docs)

            active_filters = dict(explicit_filters or {})
            overridden_filters = {}
            used_sources = []

            if not curr_is_topic_shift:
                if len(company_history) >= 2:
                    overridden_filters["company_name"] = {
                        "from": initial_company,
                        "to": current_company,
                    }
                if current_company:
                    active_filters["company_name"] = current_company
                if current_project:
                    active_filters["project_name"] = current_project

            eff_folder_hints: list[str] = [] if curr_is_topic_shift else list(history_folder_hints)
            eff_file_hints: list[str] = [] if curr_is_topic_shift else list(history_file_hints)
            for lh in curr_location_hints:
                lh_val = str(lh.get("value") or "").strip()
                if not lh_val:
                    continue
                if lh.get("hint_type") == "folder":
                    if lh_val not in eff_folder_hints:
                        eff_folder_hints.append(lh_val)
                else:
                    if lh_val not in eff_file_hints:
                        eff_file_hints.append(lh_val)
                    if not lh.get("has_extension") and lh_val not in eff_folder_hints:
                        eff_folder_hints.append(lh_val)
                used_sources.append(f"location_hint={lh_val}")
            if eff_folder_hints:
                active_filters["folder_hints"] = list(dict.fromkeys(eff_folder_hints))
            if eff_file_hints:
                active_filters["file_hints"] = list(dict.fromkeys(eff_file_hints))
            for uc in curr_corrections:
                used_sources.append(f"user_correction={uc['kind']}")

            # Year resolution (User override NEVER gets clobbered by prior year)
            resolved_years = []
            wants_same_year = any(m in norm_q for m in _SAME_YEAR_MARKERS)
            if curr_years:
                resolved_years = list(curr_years)
                active_filters["year"] = curr_years[-1]
                if prior_years and prior_years[-1] not in curr_years:
                    overridden_filters["year"] = {"from": prior_years[-1], "to": curr_years[-1]}
            elif wants_same_year:
                if len(prior_years) == 1 or (len(prior_years) > 1 and history):
                    chosen_y = prior_years[-1]
                    resolved_years = [chosen_y]
                    active_filters["year"] = chosen_y
                    used_sources.append(f"year={chosen_y}")
                else:
                    return PreparedConversationContext(
                        session_id=session_id,
                        original_query=raw_q,
                        resolved_query=raw_q,
                        prior_doc_ids=[d["doc_id"] for d in session_files],
                        prior_files=session_files,
                        needs_clarification=True,
                        clarification_question="Önceki sohbette hangi yılı kastettiğiniz net bulunamadı; lütfen yılı (ör. 2024) belirtin.",
                        context_used={
                            "session_id": session_id,
                            "applied": False,
                            "needs_clarification": True,
                            "reason": "missing_prior_year",
                            "target_doc_ids": [],
                            "target_file_names": [],
                            "active_filters": active_filters,
                            "session_summary": session_summary,
                        },
                        sanitized_history=sanitized_hist,
                        session_summary=session_summary,
                        referenced_messages=referenced_messages,
                        draft_versions=draft_versions,
                        target_draft=target_draft,
                    )

            # Role / restrictive filter resolution (User override ALWAYS wins)
            if curr_role:
                active_filters["role"] = curr_role
                if prior_roles and prior_roles[-1] != curr_role:
                    overridden_filters["role"] = {"from": prior_roles[-1], "to": curr_role}
            elif prior_roles and (wants_same_year or any(m in norm_q for m in _OTHER_DOC_MARKERS + _SAME_DOC_MARKERS)):
                if not any(w in norm_q for w in ("tum personel", "herkes", "butun", "tumu", "genel")):
                    active_filters["role"] = prior_roles[-1]
                    used_sources.append(f"role={prior_roles[-1]}")

            # Document & attachment reference resolution
            norm_curr_atts = list(current_attachments or ())
            norm_sess_atts = list(session_attachments or ())
            ord_item_num = self._extract_ordinal_item_ref(norm_q)
            wants_other_doc = any(m in norm_q for m in _OTHER_DOC_MARKERS)
            has_attached_doc_ref = bool(_ATTACHED_DOC_REF_RE.search(norm_q))
            wants_same_doc = (not wants_other_doc) and (ord_item_num is None) and (
                any(m in norm_q for m in _SAME_DOC_MARKERS)
                or (
                    has_attached_doc_ref
                    and bool(norm_curr_atts or norm_sess_atts or last_turn_files or session_files or target_draft is not None)
                )
                or (is_verification_query and bool(last_turn_files or session_files or norm_curr_atts or norm_sess_atts))
            )

            inherited_retry_query = None
            if _RETRY_QUERY_RE.search(norm_q):
                last_asst_status = str(assistant_messages[-1].get("status") or "").lower() if assistant_messages else ""
                last_user_status = str(user_messages[-1].get("status") or "").lower() if user_messages else ""
                if last_asst_status in {"partial", "failed"} or last_user_status in {"partial", "failed"}:
                    for um in reversed(user_messages):
                        u_txt = str(um.get("content") or "").strip()
                        if not u_txt:
                            continue
                        u_txt_norm = normalize_turkish(u_txt.lower())
                        if _RETRY_QUERY_RE.fullmatch(u_txt_norm.strip(" .!?,:;")):
                            continue
                        inherited_retry_query = u_txt
                        break

            target_docs = []
            target_attachments = []
            excluded_doc_ids = []
            active_edit_aid = str((active_edit_context or {}).get("active_attachment_id") or "").strip()

            def _pick_session_attachment() -> list[dict[str, Any]]:
                if not norm_sess_atts:
                    return []
                named_matches = [
                    a for a in norm_sess_atts
                    if a.get("file_name") and normalize_turkish(str(a["file_name"]).lower()) in norm_q
                ]
                if named_matches:
                    return [named_matches[-1]]
                if active_edit_aid:
                    pinned = [a for a in norm_sess_atts if a.get("attachment_id") == active_edit_aid]
                    if pinned:
                        return [pinned[-1]]
                return [norm_sess_atts[-1]]

            named_sess_atts = (
                [
                    a for a in norm_sess_atts
                    if a.get("file_name") and normalize_turkish(str(a["file_name"]).lower()) in norm_q
                ]
                if (norm_sess_atts and not curr_is_topic_shift and not wants_other_doc)
                else []
            )
            curr_att_named = bool(
                norm_curr_atts
                and any(a.get("file_name") and normalize_turkish(str(a["file_name"]).lower()) in norm_q for a in norm_curr_atts)
            )

            if unanswered_prior_msg is not None:
                unans_atts_raw = list(unanswered_prior_msg.get("attachments") or ())
                if unans_atts_raw:
                    sess_att_by_id = {
                        str(a.get("attachment_id") or a.get("id") or ""): a
                        for a in norm_sess_atts
                        if (a.get("attachment_id") or a.get("id"))
                    }
                    sess_att_by_name = {
                        normalize_turkish(str(a.get("file_name") or "").lower()): a
                        for a in norm_sess_atts
                        if a.get("file_name")
                    }
                    for ua in unans_atts_raw:
                        ua_id = str(ua.get("attachment_id") or ua.get("id") or "").strip()
                        ua_fn = normalize_turkish(str(ua.get("file_name") or "").lower())
                        matched_sa = sess_att_by_id.get(ua_id) or (sess_att_by_name.get(ua_fn) if ua_fn else None)
                        target_attachments.append(dict(matched_sa) if matched_sa else dict(ua))
                elif norm_sess_atts:
                    target_attachments = _pick_session_attachment()
                if not inherited_retry_query:
                    inherited_retry_query = str(unanswered_prior_msg.get("content") or "").strip() or None
                used_sources.append(f"unanswered_user_followup={unanswered_prior_msg['message_id']}")
                if target_attachments:
                    used_sources.append(
                        "unanswered_attachment=" + ",".join(a.get("file_name") or a.get("attachment_id") or "" for a in target_attachments)
                    )

            wants_email_followup = bool(
                not curr_is_topic_shift
                and session_email_sources
                and not curr_named_docs
                and not target_attachments
                and not wants_other_doc
                and (
                    any(m in norm_q for m in _EMAIL_REF_MARKERS)
                    or (wants_same_doc and target_draft is None and not last_turn_files and not session_files)
                )
            )

            if not target_attachments and norm_curr_atts and not wants_other_doc and (wants_same_doc or has_attached_doc_ref or curr_att_named):
                target_attachments = list(norm_curr_atts)
                used_sources.append(
                    "current_attachment=" + ",".join(a["file_name"] for a in target_attachments if a.get("file_name"))
                )
            elif not target_attachments and curr_named_docs and not wants_other_doc:
                target_docs = curr_named_docs
                if session_files and {d["doc_id"] for d in session_files} != {d["doc_id"] for d in curr_named_docs}:
                    overridden_filters["documents"] = [d["file_name"] for d in curr_named_docs]
            elif not target_attachments and named_sess_atts:
                target_attachments = [named_sess_atts[-1]]
                used_sources.append(
                    "named_session_attachment=" + str(target_attachments[0].get("file_name") or "")
                )
            elif (
                not target_attachments
                and wants_same_doc
                and not wants_other_doc
                and norm_sess_atts
                and not curr_is_topic_shift
                and (
                    has_attached_doc_ref
                    or not last_turn_files
                    or bool(active_edit_aid and any(a.get("attachment_id") == active_edit_aid for a in norm_sess_atts))
                    or bool(
                        assistant_messages
                        and any(c.get("source_type") == "attached" for c in (assistant_messages[-1].get("citations") or []))
                    )
                )
            ):
                target_attachments = _pick_session_attachment()
                if target_attachments:
                    used_sources.append(
                        "session_attachment=" + ",".join(a["file_name"] for a in target_attachments if a.get("file_name"))
                    )
            elif wants_other_doc:
                last_ids = {d["doc_id"] for d in last_turn_files}
                remaining = [d for d in session_files if d["doc_id"] not in last_ids]
                if len(session_files) >= 2 and len(remaining) == 1:
                    target_docs = [remaining[0]]
                    excluded_doc_ids = sorted(last_ids)
                    used_sources.append(f"other_doc={remaining[0]['file_name']}")
                else:
                    candidate_names = [d["file_name"] for d in (remaining if remaining else session_files)]
                    if not candidate_names and indexed_docs:
                        candidate_names = [str(d["file_name"]) for d in indexed_docs][:4]
                    opts = candidate_names[:4]
                    opts_txt = f" ({', '.join(opts)})" if opts else ""
                    return PreparedConversationContext(
                        session_id=session_id,
                        original_query=raw_q,
                        resolved_query=raw_q,
                        prior_doc_ids=[d["doc_id"] for d in session_files],
                        prior_files=session_files,
                        needs_clarification=True,
                        clarification_question=f"'Diğer belge' ifadesi birden fazla aday nedeniyle belirsiz. Hangi belgeyi kastediyorsunuz{opts_txt}?",
                        clarification_options=opts,
                        context_used={
                            "session_id": session_id,
                            "applied": False,
                            "needs_clarification": True,
                            "reason": "ambiguous_other_document",
                            "candidates": opts,
                            "target_doc_ids": [],
                            "target_file_names": [],
                            "active_filters": active_filters,
                            "session_summary": session_summary,
                        },
                        sanitized_history=sanitized_hist,
                        session_summary=session_summary,
                        referenced_messages=referenced_messages,
                        draft_versions=draft_versions,
                        target_draft=target_draft,
                    )
            elif wants_email_followup:
                pass
            elif wants_same_doc and not target_attachments:
                # Eğer kullanıcı "bu belgeyi PDF yap" gibi kendi yazdığımız taslağı kastediyorsa ve arşiv belgesi yoksa taslak yoluna devam et
                if target_draft is not None and not last_turn_files and not session_files:
                    pass
                elif len(last_turn_files) == 1:
                    target_docs = [last_turn_files[0]]
                    used_sources.append(f"same_doc={last_turn_files[0]['file_name']}")
                elif len(last_turn_files) > 1:
                    opts = [d["file_name"] for d in last_turn_files[:4]]
                    return PreparedConversationContext(
                        session_id=session_id,
                        original_query=raw_q,
                        resolved_query=raw_q,
                        prior_doc_ids=[d["doc_id"] for d in session_files],
                        prior_files=session_files,
                        needs_clarification=True,
                        clarification_question=f"Önceki adımda birden fazla belge kullanıldı ({', '.join(opts)}). Hangisini inceleyeyim?",
                        clarification_options=opts,
                        context_used={
                            "session_id": session_id,
                            "applied": False,
                            "needs_clarification": True,
                            "reason": "ambiguous_this_document",
                            "candidates": opts,
                            "target_doc_ids": [],
                            "target_file_names": [],
                            "active_filters": active_filters,
                            "session_summary": session_summary,
                        },
                        sanitized_history=sanitized_hist,
                        session_summary=session_summary,
                        referenced_messages=referenced_messages,
                        draft_versions=draft_versions,
                        target_draft=target_draft,
                    )
                elif len(session_files) == 1:
                    target_docs = [session_files[0]]
                    used_sources.append(f"same_doc={session_files[0]['file_name']}")
                elif norm_sess_atts and not curr_is_topic_shift:
                    target_attachments = _pick_session_attachment()
                    if target_attachments:
                        used_sources.append(
                            "session_attachment=" + ",".join(a["file_name"] for a in target_attachments if a.get("file_name"))
                        )
                else:
                    return PreparedConversationContext(
                        session_id=session_id,
                        original_query=raw_q,
                        resolved_query=raw_q,
                        prior_doc_ids=[],
                        prior_files=[],
                        needs_clarification=True,
                        clarification_question="Bu sohbette henüz referans verilecek bir belge seçilmedi. Lütfen belge adını veya kodunu belirtin.",
                        context_used={
                            "session_id": session_id,
                            "applied": False,
                            "needs_clarification": True,
                            "reason": "missing_prior_document",
                            "target_doc_ids": [],
                            "target_file_names": [],
                            "active_filters": active_filters,
                            "session_summary": session_summary,
                        },
                        sanitized_history=sanitized_hist,
                        session_summary=session_summary,
                        referenced_messages=referenced_messages,
                        draft_versions=draft_versions,
                        target_draft=target_draft,
                    )

            if curr_location_hints and indexed_docs and not target_docs and not target_attachments and not wants_other_doc:
                hint_matched_docs: list[dict[str, Any]] = []
                for lh in curr_location_hints:
                    lh_toks = [t for t in re.findall(r"[a-z0-9]{3,}", normalize_turkish(str(lh.get("value") or "").lower()))]
                    if not lh_toks:
                        continue
                    for d_idx in indexed_docs:
                        d_blob = normalize_turkish(f"{d_idx.get('file_path') or ''} {d_idx.get('file_name') or ''}".lower())
                        if all(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", d_blob) for t in lh_toks):
                            self._merge_file_entry(
                                hint_matched_docs,
                                {
                                    "doc_id": int(d_idx["id"]),
                                    "file_name": str(d_idx.get("file_name") or ""),
                                    "file_path": str(d_idx.get("file_path") or ""),
                                    "version_id": None,
                                },
                            )
                if 1 <= len(hint_matched_docs) <= 10:
                    target_docs = hint_matched_docs

            if wants_email_followup and session_email_sources:
                email_source_ids_carried = [
                    es.get("email_message_id")
                    for es in session_email_sources
                    if es.get("email_message_id") is not None
                ]
                used_sources.append(
                    "email_source=" + ",".join(str(x) for x in email_source_ids_carried)
                    if email_source_ids_carried
                    else "email_source=session"
                )
                es_msg_ids = {int(es["message_id"]) for es in session_email_sources if es.get("message_id") is not None}
                for am in assistant_messages:
                    if int(am["message_id"]) in es_msg_ids:
                        _add_referenced_msg(am, reason="prior_email_source")

            if not target_attachments and inherited_retry_query and norm_sess_atts and not curr_is_topic_shift and not target_docs:
                target_attachments = _pick_session_attachment()
                if target_attachments:
                    used_sources.append(
                        "retry_session_attachment=" + ",".join(a["file_name"] for a in target_attachments if a.get("file_name"))
                    )
            if inherited_retry_query:
                used_sources.append("inherited_retry_query")

            # Elliptical short follow-up resolution
            meaningful_words = [
                w for w in re.findall(r"[a-z0-9]+", norm_q)
                if w not in _STOP_ONLY and not _YEAR_RE.fullmatch(w)
            ]
            is_short_followup = bool(
                history
                and not curr_is_topic_shift
                and not wants_place_followup
                and not (
                    wants_first_user_msg
                    or wants_first_draft
                    or wants_prior_assistant_recall
                    or wants_current_company_q
                    or target_draft is not None
                )
                and (
                    curr_role is not None
                    or wants_same_year
                    or wants_other_doc
                    or wants_same_doc
                    or (bool(curr_years) and len(meaningful_words) <= 2)
                    or any(norm_q.startswith(pfx) for pfx in _ELLIPTICAL_PREFIXES)
                )
                and len(meaningful_words) <= 4
            )
            carried_topic = ""
            if is_short_followup and prior_user_topics:
                for prev_u in reversed(prior_user_topics):
                    if len(prev_u.split()) >= 2:
                        carried_topic = prev_u
                        break
                if not target_docs and not curr_named_docs:
                    if len(last_turn_files) == 1:
                        target_docs = [last_turn_files[0]]
                        used_sources.append(f"carried_doc={last_turn_files[0]['file_name']}")
                    elif len(session_files) == 1:
                        target_docs = [session_files[0]]
                        used_sources.append(f"carried_doc={session_files[0]['file_name']}")
                if not resolved_years and prior_years and not curr_years:
                    resolved_years = [prior_years[-1]]
                    active_filters["year"] = prior_years[-1]
                    used_sources.append(f"carried_year={prior_years[-1]}")

            # Numaralı liste öğesi ("5. maddedeki şantiye") ve dava kişi/bağlam takibi çözümlemesi
            if ord_item_num is not None and not curr_is_topic_shift and assistant_messages:
                for am in reversed(assistant_messages):
                    parsed_items = self._parse_numbered_list_items(am.get("content") or "")
                    if ord_item_num not in parsed_items:
                        continue
                    if len(parsed_items) < 2 and not re.search(r"\b(?:madde|sira|santiye|proje)\b", norm_q):
                        continue
                    item_info = parsed_items[ord_item_num]
                    item_title = str(item_info.get("title") or "").strip()
                    if not item_title:
                        continue
                    item_title_norm = normalize_turkish(item_title.lower())
                    dist_tokens = [
                        t for t in re.findall(r"[a-z0-9]{3,}", item_title_norm)
                        if t not in _SITE_GENERIC_WORDS and not t.isdigit()
                    ]
                    if not dist_tokens:
                        dist_tokens = [t for t in re.findall(r"[a-z0-9]{3,}", item_title_norm) if not t.isdigit()]
                    item_doc_ids_set = set(item_info.get("doc_ids") or [])
                    matched_item_docs: list[dict[str, Any]] = []
                    seen_m_ids: set[int] = set()
                    for c in (am.get("citations") or []):
                        if not isinstance(c, dict) or c.get("source_type") == "web" or c.get("doc_id") is None:
                            continue
                        c_did = int(c["doc_id"])
                        c_fp = str(c.get("file_path") or "").strip()
                        if not c_fp and self.catalog is not None:
                            try:
                                d_row_i = self.catalog.get_document_by_id(c_did)
                                c_fp = str((d_row_i or {}).get("file_path") or "").strip()
                            except Exception:
                                c_fp = ""
                        c_blob = normalize_turkish(
                            f"{c.get('file_name') or ''} {c_fp} {c.get('snippet') or ''} {c.get('excerpt') or ''}".lower()
                        )
                        is_match = (c_did in item_doc_ids_set) or (
                            bool(dist_tokens) and all(t in c_blob for t in dist_tokens)
                        )
                        if is_match and c_did not in seen_m_ids:
                            seen_m_ids.add(c_did)
                            matched_item_docs.append({
                                "doc_id": c_did,
                                "file_name": str(c.get("file_name") or f"Belge #{c_did}"),
                                "file_path": c_fp,
                                "version_id": c.get("version_id"),
                            })
                    for explicit_did in sorted(item_doc_ids_set):
                        if explicit_did not in seen_m_ids:
                            if self.catalog is not None:
                                try:
                                    d_row_e = self.catalog.get_document_by_id(explicit_did)
                                    if d_row_e and not d_row_e.get("is_deleted"):
                                        seen_m_ids.add(explicit_did)
                                        matched_item_docs.append({
                                            "doc_id": explicit_did,
                                            "file_name": str(d_row_e.get("file_name") or f"Belge #{explicit_did}"),
                                            "file_path": str(d_row_e.get("file_path") or ""),
                                            "version_id": None,
                                        })
                                        continue
                                except Exception:
                                    pass
                            sf_hit = next((sf for sf in session_files if int(sf["doc_id"]) == explicit_did), None)
                            seen_m_ids.add(explicit_did)
                            matched_item_docs.append(
                                dict(sf_hit)
                                if sf_hit is not None
                                else {
                                    "doc_id": explicit_did,
                                    "file_name": f"Belge #{explicit_did}",
                                    "file_path": "",
                                    "version_id": None,
                                }
                            )

                    if not matched_item_docs and dist_tokens:
                        sector_words = {
                            "tekstil", "insaat", "yapi", "muhendislik", "ticaret",
                            "sanayi", "limited", "anonim", "ltd", "sti", "grup",
                        }
                        core_dist_tokens = [t for t in dist_tokens if t not in sector_words] or dist_tokens
                        other_item_tokens: list[set[str]] = []
                        for o_idx, o_info in parsed_items.items():
                            if o_idx == ord_item_num:
                                continue
                            o_norm = normalize_turkish(str(o_info.get("title") or "").lower())
                            o_toks = {
                                t for t in re.findall(r"[a-z0-9]{3,}", o_norm)
                                if t not in _SITE_GENERIC_WORDS and t not in sector_words and not t.isdigit()
                            }
                            if o_toks:
                                other_item_tokens.append(o_toks)
                        cand_pool = list(am.get("citations") or []) + list(session_files)
                        for c in cand_pool:
                            if not isinstance(c, dict) or c.get("source_type") == "web" or c.get("doc_id") is None:
                                continue
                            c_did = int(c["doc_id"])
                            if c_did in seen_m_ids:
                                continue
                            c_fp = str(c.get("file_path") or "").strip()
                            if not c_fp and self.catalog is not None:
                                try:
                                    d_row_i = self.catalog.get_document_by_id(c_did)
                                    c_fp = str((d_row_i or {}).get("file_path") or "").strip()
                                except Exception:
                                    c_fp = ""
                            c_blob = normalize_turkish(
                                f"{c.get('file_name') or ''} {c_fp} {c.get('snippet') or ''} {c.get('excerpt') or ''}".lower()
                            )
                            if all(t in c_blob for t in core_dist_tokens) and not any(
                                all(ot in c_blob for ot in o_toks) for o_toks in other_item_tokens
                            ):
                                seen_m_ids.add(c_did)
                                matched_item_docs.append({
                                    "doc_id": c_did,
                                    "file_name": str(c.get("file_name") or f"Belge #{c_did}"),
                                    "file_path": c_fp,
                                    "version_id": c.get("version_id"),
                                })

                    resolved_list_item = {
                        "index": ord_item_num,
                        "title": item_title,
                        "raw_text": item_info.get("raw_text") or item_title,
                        "doc_ids": [d["doc_id"] for d in matched_item_docs],
                    }
                    curr_active_place = item_title
                    active_filters["project_name"] = item_title
                    active_filters["place"] = item_title
                    if not project_history or normalize_turkish(project_history[-1]["value"].lower()) != item_title_norm:
                        project_history.append({"message_id": am.get("message_id"), "value": item_title})
                    session_summary["entities"]["current_project"] = item_title
                    session_summary["entities"]["current_place"] = item_title
                    session_summary["entities"]["project_history"] = project_history
                    if matched_item_docs and not curr_named_docs:
                        target_docs = matched_item_docs
                    used_sources.append(f"numbered_item={ord_item_num}:{item_title}")
                    break

            if not curr_case_ctx.get("person") and _is_lawsuit_query_text(raw_q) and person_history and not curr_is_topic_shift:
                active_case_person = str(person_history[-1]["value"])
                if not resolved_persons:
                    resolved_persons = [active_case_person]
                active_filters["person"] = active_case_person
                session_summary["entities"]["active_person"] = active_case_person
                session_summary["entities"]["resolved_persons"] = resolved_persons
                used_sources.append(f"case_person={active_case_person}")
                ref_case_mid = None
                if case_history and isinstance(case_history[-1].get("message_id"), int):
                    ref_case_mid = int(case_history[-1]["message_id"])
                elif person_history and isinstance(person_history[-1].get("message_id"), int):
                    ref_case_mid = int(person_history[-1]["message_id"])
                if ref_case_mid is not None:
                    for m_cand in [*assistant_messages, *user_messages]:
                        if int(m_cand["message_id"]) == ref_case_mid:
                            _add_referenced_msg(m_cand, reason="prior_case_context")
                            break
            elif curr_case_ctx.get("person"):
                active_filters["person"] = curr_case_ctx["person"]
                used_sources.append(f"case_person={curr_case_ctx['person']}")

            if (
                read_documents_map
                and not curr_is_topic_shift
                and ord_item_num is None
                and not wants_other_doc
                and not target_attachments
            ):
                cmp_person = str(active_filters.get("person") or (resolved_persons[0] if resolved_persons else "") or "").strip()
                cmp_place = str(curr_active_place or "").strip()
                is_lawsuit_q = _is_lawsuit_query_text(raw_q)
                matched_read_docs: list[dict[str, Any]] = []
                for rd in read_documents_map.values():
                    rd_did = int(rd["doc_id"])
                    if rd_did in excluded_wrong_party_doc_ids:
                        continue
                    rd_topic = str(rd.get("topic_or_person") or "").strip()
                    matches_person = bool(cmp_person and rd_topic and _names_match_folded(cmp_person, rd_topic))
                    matches_place = bool(
                        cmp_place
                        and rd_topic
                        and normalize_turkish(cmp_place.lower()) == normalize_turkish(rd_topic.lower())
                    )
                    matches_explicit = any(int(nd["doc_id"]) == rd_did for nd in curr_named_docs)
                    matches_same_turn = bool(
                        (wants_same_doc or is_lawsuit_q)
                        and any(int(lt["doc_id"]) == rd_did for lt in last_turn_files)
                    )
                    matches_unscoped_case = bool(cmp_person and is_lawsuit_q and not rd_topic)
                    if matches_person or matches_place or matches_explicit or matches_same_turn or matches_unscoped_case:
                        matched_read_docs.append(rd)
                if matched_read_docs:
                    read_doc_ids_carried = [int(rd["doc_id"]) for rd in matched_read_docs]
                    used_sources.append("read_documents=" + ",".join(str(x) for x in read_doc_ids_carried))
                    rd_msg_ids = {int(rd["message_id"]) for rd in matched_read_docs if isinstance(rd.get("message_id"), int)}
                    for am in assistant_messages:
                        if int(am["message_id"]) in rd_msg_ids:
                            _add_referenced_msg(am, reason="prior_read_document_context")
                    if not target_docs:
                        for rd in matched_read_docs:
                            self._merge_file_entry(
                                target_docs,
                                {
                                    "doc_id": rd["doc_id"],
                                    "file_name": rd["file_name"],
                                    "file_path": rd.get("file_path") or "",
                                    "version_id": rd.get("version_id"),
                                },
                            )
                    else:
                        existing_t_ids = {int(td["doc_id"]) for td in target_docs}
                        for rd in matched_read_docs:
                            if int(rd["doc_id"]) not in existing_t_ids and not curr_named_docs:
                                self._merge_file_entry(
                                    target_docs,
                                    {
                                        "doc_id": rd["doc_id"],
                                        "file_name": rd["file_name"],
                                        "file_path": rd.get("file_path") or "",
                                        "version_id": rd.get("version_id"),
                                    },
                                )

            # Build explicit, unambiguous resolved_query
            resolved_parts: list[str] = []
            if resolved_list_item and resolved_list_item.get("title"):
                r_title = str(resolved_list_item["title"])
                if normalize_turkish(r_title.lower()) not in norm_q:
                    resolved_parts.append(r_title)
            if active_filters.get("person") and normalize_turkish(str(active_filters["person"]).lower()) not in norm_q:
                resolved_parts.append(str(active_filters["person"]))
            if wants_place_followup and curr_active_place:
                if normalize_turkish(curr_active_place.lower()) not in norm_q:
                    if curr_active_place not in resolved_parts:
                        resolved_parts.append(curr_active_place)
                used_sources.append(f"active_place={curr_active_place}")
                active_filters["place"] = curr_active_place

            if target_docs:
                doc_names_str = ", ".join(d["file_name"] for d in target_docs)
                active_filters["documents"] = [d["file_name"] for d in target_docs]
                resolved_parts.append(f"{doc_names_str}")
            elif target_attachments:
                att_names_str = ", ".join(a["file_name"] for a in target_attachments if a.get("file_name"))
                if att_names_str:
                    active_filters["attachments"] = [a["file_name"] for a in target_attachments if a.get("file_name")]
                    resolved_parts.append(att_names_str)
            elif curr_codes:
                resolved_parts.append(" ".join(curr_codes))
            elif is_short_followup and prior_codes:
                resolved_parts.append(" ".join(prior_codes))

            if resolved_years and not any(y in raw_q for y in resolved_years):
                resolved_parts.append(f"{resolved_years[-1]}")

            if active_filters.get("role") and str(active_filters["role"]) not in norm_q:
                resolved_parts.append(f"sadece {active_filters['role']}")

            if unanswered_prior_msg is not None:
                unans_task = str(unanswered_prior_msg.get("content") or "").strip()
                status_phrase = (
                    f"dosya kapatıldı ({raw_q}), işleme devam et"
                    if "kapat" in norm_q
                    else f"kullanıcı durumu ({raw_q}), işleme devam et"
                )
                explicit_base = f"{unans_task} — [{status_phrase}]" if unans_task else status_phrase
            else:
                explicit_base = raw_q
            if target_docs and (wants_other_doc or wants_same_doc):
                doc_names_str = ", ".join(d["file_name"] for d in target_docs)
                explicit_base = re.sub(
                    r"\b(?:diğer|diger|öteki|oteki|ikinci)\s+(?:belge(?:yi|de|nin|si|ler)?|dosya(?:yı|yi|da|nın|nin|sı|si)?|sözleşme(?:yi|de|nin)?|sozlesme(?:yi|de|nin)?|rapor(?:u|da|un)?|belge|dosya)\b|\b(?:diğeri|digeri|öteki|oteki)\b",
                    doc_names_str,
                    explicit_base,
                    flags=re.IGNORECASE,
                )
                explicit_base = re.sub(
                    r"\b(?:bu|aynı|ayni|o|yukarıdaki|yukaridaki)\s+(?:belge(?:yi|de|nin|si)?|dosya(?:yı|yi|da|nın|nin|sı|si)?|sözleşme(?:yi|de|nin)?|sozlesme(?:yi|de|nin)?|rapor(?:u|da|un)?)\b|\bbunun\b",
                    doc_names_str,
                    explicit_base,
                    flags=re.IGNORECASE,
                )
            elif target_attachments and wants_same_doc:
                att_names_str = ", ".join(a["file_name"] for a in target_attachments if a.get("file_name"))
                if att_names_str:
                    explicit_base = re.sub(
                        r"\b(?:bu|aynı|ayni|o|yukarıdaki|yukaridaki)\s+(?:belge(?:yi|de|nin|si)?|dosya(?:yı|yi|da|nın|nin|sı|si)?|sözleşme(?:yi|de|nin)?|sozlesme(?:yi|de|nin)?|rapor(?:u|da|un)?)\b|\b(?:belge(?:m|mde|mdeki|mi|min)?|dosya(?:m|mda|mdaki|mi|min)?)\b",
                        att_names_str,
                        explicit_base,
                        flags=re.IGNORECASE,
                    )
            if resolved_years and wants_same_year:
                explicit_base = re.sub(
                    r"\b(?:aynı|ayni|o)\s+(?:yıl(?:da|ın|ı|a)?|yil(?:da|in|i|a)?|dönem(?:de|in|i)?|donem(?:de|in|i)?|sene(?:de|nin|yi)?)\b",
                    f"{resolved_years[-1]} yılı",
                    explicit_base,
                    flags=re.IGNORECASE,
                )

            if carried_topic and unanswered_prior_msg is None and not any(w in norm_q for w in ("ozet", "karsilastir", "nedir", "toplam", "ortalama", "hesapla")):
                cleaned_topic = _YEAR_RE.sub("", carried_topic)
                cleaned_topic = _RESTRICTIVE_FILTER_RE.sub("", cleaned_topic)
                cleaned_topic = " ".join(cleaned_topic.split()).strip(" ,.-")
                if cleaned_topic:
                    explicit_base = f"{cleaned_topic} ({explicit_base})"
                    used_sources.append("carried_topic")

            if resolved_parts:
                extra_tokens = [
                    p for p in resolved_parts
                    if p.lower() not in explicit_base.lower()
                ]
                resolved_query = (f"{' · '.join(extra_tokens)} — {explicit_base}" if extra_tokens else explicit_base)
            else:
                resolved_query = explicit_base

        if referenced_messages:
            used_sources.append(f"referenced_messages={[m['message_id'] for m in referenced_messages]}")
        if target_draft is not None:
            used_sources.append(
                f"target_draft={target_draft['version_tag']}@msg_{target_draft['message_id']}"
            )
        if curr_is_topic_shift:
            used_sources.append("topic_shift_reset")
        if excluded_wrong_party_doc_ids and not curr_is_topic_shift and not is_curr_clock_turn:
            excluded_doc_ids = sorted(set(excluded_doc_ids) | excluded_wrong_party_doc_ids)

        resolved_list_item_val = resolved_list_item
        if is_curr_clock_turn:
            target_attachments = []
            inherited_retry_query = None
            read_doc_ids_carried = []
            email_source_ids_carried = []
        applied = bool(
            used_sources
            or overridden_filters
            or resolved_query != raw_q
            or target_docs
            or target_attachments
            or inherited_retry_query
            or referenced_messages
            or target_draft is not None
            or resolved_list_item_val is not None
            or read_doc_ids_carried
            or email_source_ids_carried
        )
        context_used = {
            "session_id": session_id,
            "applied": applied,
            "used_sources": used_sources,
            "resolved_query": resolved_query,
            "target_doc_ids": [d["doc_id"] for d in target_docs],
            "target_file_names": [d["file_name"] for d in target_docs],
            "read_doc_ids": read_doc_ids_carried,
            "email_source_ids": email_source_ids_carried,
            "target_attachment_ids": [a["attachment_id"] for a in target_attachments if a.get("attachment_id")],
            "target_attachment_names": [a["file_name"] for a in target_attachments if a.get("file_name")],
            "inherited_retry_query": inherited_retry_query,
            "unanswered_prior_user_message": unanswered_prior_summary if not is_curr_clock_turn else None,
            "active_filters": active_filters,
            "overridden_filters": overridden_filters,
            "active_place": curr_active_place,
            "resolved_persons": resolved_persons,
            "resolved_list_item": resolved_list_item_val,
            "ordinal_person_index": ordinal_person_index,
            "topic_shifted": curr_is_topic_shift,
            "is_clock_turn": is_curr_clock_turn,
            "used_prior_turns": len(history),
            "needs_clarification": False,
            "requires_archive_reverification": is_verification_query,
            "referenced_message_ids": [m["message_id"] for m in referenced_messages],
            "target_draft_version": target_draft["version_tag"] if target_draft else None,
            "target_draft_message_id": target_draft["message_id"] if target_draft else None,
            "edit_instructions": edit_instructions if target_draft else None,
            "session_summary": session_summary,
        }

        extra_ents = list(resolved_persons) if not curr_is_topic_shift and not is_curr_clock_turn else []
        if resolved_list_item_val and resolved_list_item_val.get("title"):
            extra_ents.append(str(resolved_list_item_val["title"]))
        return PreparedConversationContext(
            session_id=session_id,
            original_query=raw_q,
            resolved_query=resolved_query,
            prior_doc_ids=[d["doc_id"] for d in session_files],
            prior_files=session_files,
            target_doc_ids=[d["doc_id"] for d in target_docs],
            target_file_names=[d["file_name"] for d in target_docs],
            excluded_doc_ids=excluded_doc_ids,
            resolved_entities=list(dict.fromkeys((curr_codes or ([] if curr_is_topic_shift or is_curr_clock_turn else prior_codes)) + extra_ents)),
            resolved_years=resolved_years,
            active_filters=active_filters,
            context_used=context_used,
            needs_clarification=False,
            clarification_question=None,
            sanitized_history=sanitized_hist,
            session_summary=session_summary,
            referenced_messages=referenced_messages,
            draft_versions=draft_versions,
            target_draft=target_draft,
            active_workbook_edit=active_edit_context,
            session_attachments=list(session_attachments or ()),
        )
