"""İstanbulzemin AI — Kanıtlı Toplu Arşiv Araştırması, Görev Tabanlı Kalıcı Devam ve Doğrulanmış Excel Teslimi Servisi.

Özellikler:
- Normal `"şu belgeyi bul"` aramalarındaki 50 sonuç sınırını değiştirmeden, kapsamlı liste/envanter
  isteklerinde erişilebilir kataloğu sayfalı ve kararlı sırayla tarar (50 sınırını aşar).
- İki geçişli arama yürütür:
  1) İlk geçiş: kapsam + tarama anı kaydı, aday belgeleri FTS5/hücre/dosya adıyla keşif,
     sürüm başına tek çıkarım (`doc_id`, `version_id`), okunamayan belgeleri ayrı sayma.
  2) İkinci geçiş: yalnızca eksik alan/çelişki/adaşlık/dolaylı kanıt varsa hedefli yeniden arama.
- Eğitmen, onaylayan, boş şablon, örnek ifade, yalnız SGK işe giriş ve imzasız formu ayırt eder;
  kanıtsız hiçbir satırı `"Aktif"` veya `"Eğitim Tamamlandı"` olarak yayımlamaz.
- Ara sonuçları `bulk_research_plans`, `bulk_document_queue`, `bulk_entity_candidates` ve
  `bulk_evidence_records` tablolarında saklar; kesinti veya uygulama yeniden başlatması sonrasında
  sıfır satır/kanıt/çıktı tekrarıyla kaldığı yerden devam eder.
- Yalnız Excel aşamasında hata oluşursa kaynak taramayı tekrarlamadan kalıcı veri kümesinden
  `.xlsx` dosyasını yeniden üretir ve atomik olarak teslim eder.
"""

from __future__ import annotations

import hashlib
import re
import time
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from models.catalog_model import CatalogModel, normalize_turkish
from services.atomic_file_delivery import atomic_deliver_file
from services.bulk_excel_writer import build_verified_bulk_excel, verify_bulk_excel_file
from services.pdf_export_service import resolve_user_desktop_dir, sanitize_pdf_filename
from services.phase_timings import PhaseTimings
from services.response_contract import enrich_citations, finalize_contract_fields
from services.task_registry_service import TaskRegistryService

_BULK_ACTION_VERBS = (
    "listele",
    "listesini cikar",
    "listesini hazirla",
    "listesini olustur",
    "liste cikar",
    "dokumunu cikar",
    "dokumunu hazirla",
    "dokumu",
    "envanterini cikar",
    "envanter",
    "kayitli kisileri",
    "kisileri listele",
    "personeli listele",
    "belgeleri listele",
    "belgelerini listele",
    "sertifikalarini listele",
    "sertifikalari listele",
    "kayitlarini listele",
    "kayitlari listele",
    "tum projelerdeki",
    "butun projelerdeki",
    "arsivdeki tum",
    "arsivdeki butun",
)

_CALIBRATION_KEYWORDS = (
    "kalibrasyon",
    "kalibre",
    "cihaz",
    "ekipman",
    "olcum aleti",
    "test cihazi",
    "terazi",
    "manometre",
    "kumpas",
    "dinamometre",
    "inklinometre",
    "ekstansometre",
)

_PERSON_ENTITY_KEYWORDS = (
    "kisi",
    "kisiler",
    "kisileri",
    "personel",
    "calisan",
    "isci",
    "eleman",
    "katilimci",
    "kadro",
    "ekip",
    "kimler",
)

_ISG_KEYWORDS = (
    "isg",
    "is sagligi",
    "is guvenligi",
    "oryantasyon",
    "egitim",
    "saglik gozetimi",
    "periyodik muayene",
)

_DATE_PAT_RE = re.compile(r"\b(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2})\b")
_REV_PAT_RE = re.compile(r"\b(?:rev(?:izyon)?\.?\s*[-:]?\s*\d+|v\d+)\b", re.IGNORECASE)

_TR_NAME_STOPWORDS = {
    "ad",
    "adi",
    "soyad",
    "soyadi",
    "personel",
    "katilimci",
    "egitmen",
    "onaylayan",
    "proje",
    "santiye",
    "firma",
    "sirket",
    "isveren",
    "tarih",
    "durum",
    "imza",
    "imzali",
    "imzasiz",
    "tamamlandi",
    "egitim",
    "isg",
    "temel",
    "belge",
    "kayit",
    "ornek",
    "sablon",
    "taslak",
    "bos",
    "cihaz",
    "kalibrasyon",
    "sertifika",
    "gecerli",
    "uygun",
    "sgk",
    "ise",
    "giris",
    "bildirgesi",
    "revizyon",
    "sayfa",
    "bolum",
    "liste",
    "tablo",
    "not",
    "aciklama",
    "konu",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean_line(text: Any) -> str:
    return " ".join(str(text or "").split()).strip()


def _fingerprint(*parts: Any) -> str:
    raw = "|".join(str(p if p is not None else "") for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def _normalize_date_sort_key(date_str: str) -> str:
    s = str(date_str or "").strip()
    m = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", s)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m2 = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", s)
    if m2:
        return f"{m2.group(1)}-{m2.group(2)}-{m2.group(3)}"
    return ""


def _parse_revision_rank(rev_str: str) -> int:
    s = str(rev_str or "").strip()
    m = re.search(r"(\d+)", s)
    return int(m.group(1)) if m else 0


def _looks_like_person_name(candidate: str) -> bool:
    s = _clean_line(candidate)
    if not s or len(s) < 5 or len(s) > 70:
        return False
    if any(ch.isdigit() for ch in s):
        return False
    if any(ch in s for ch in ("...", "___", "---", "http", "@", "/", "\\", "{", "}", "[", "]")):
        return False
    words = [w.strip(".,;:()\"'") for w in s.split() if w.strip(".,;:()\"'")]
    if len(words) < 2 or len(words) > 4:
        return False
    norm_words = [normalize_turkish(w.lower()) for w in words]
    if any(nw in _TR_NAME_STOPWORDS for nw in norm_words):
        return False
    if any(len(nw) < 2 or not re.fullmatch(r"[a-z]+", nw) for nw in norm_words):
        return False
    # En az bir kelime büyük harfle başlamalı (veya tamamı büyük)
    if not all(w[0].isupper() for w in words):
        return False
    return True


def _looks_like_placeholder_value(val: str) -> bool:
    s = _clean_line(val)
    if not s:
        return True
    norm = normalize_turkish(s.lower())
    if norm in {"-", "—", "yok", "bos", "n/a", "belirtilmemis", "ornek", "sablon", "taslak", "test"}:
        return True
    if "..." in s or "___" in s or "xxx" in norm:
        return True
    if any(m in norm for m in ("ornek sablon", "gercek veri yok", "malzeme 1", "belirtilecek")):
        return True
    return False


def is_bulk_research_request(question: str) -> bool:
    """Kapsamlı toplu arşiv araştırma / envanter + liste / Excel talebini basit aramadan ayırır."""
    raw = str(question or "").strip()
    if not raw:
        return False
    from services.person_field_table_service import parse_explicit_person_field_request

    if parse_explicit_person_field_request(raw) is not None:
        return False
    norm = normalize_turkish(raw.lower().replace("’", "'"))

    # Resmî atama yazısı, sohbet devam soruları, kod/grafik veya tekil belge okuma/bulmayı koru
    if any(
        m in norm
        for m in (
            "atama yazisi",
            "gorevlendirme yazisi",
            "atama taslagi",
            "ilk mesajimda",
            "once ne cevap",
            "ikinci paragraf",
            "su belgeyi bul",
            "bu belgeyi bul",
            "matplotlib",
            "grafik ciz",
        )
    ):
        return False

    # Kullanıcının kendi elle verdiği küçük malzeme/sipariş listesi PDF'ini ayır
    if re.search(r"\b\d+\s+(?:cuval|kutu|adet|kg|litre|paket)\b", norm) and "arsiv" not in norm and "excel" not in norm:
        return False

    has_bulk_verb = any(v in norm for v in _BULK_ACTION_VERBS)
    if not has_bulk_verb:
        # "tüm projelerdeki X", "arşivdeki bütün X" + excel/tablo/rapor
        has_scope_all = bool(re.search(r"\b(?:tum|butun)\s+(?:projeler\w*|arsiv\w*|belgeler\w*|kayitlar\w*|personel\w*|cihaz\w*)\b", norm))
        has_list_intent = any(w in norm for w in ("listele", "dokum", "cikar", "excel", "xlsx", "envanter"))
        if not (has_scope_all and has_list_intent):
            return False

    # Tekil belge açma/özetleme isteklerini dışla
    if re.search(r"\b(?:bu\s+belgeyi|su\s+belgeyi|tek\s+belgeyi)\s+(?:bul|getir|ozetle)\b", norm):
        return False

    # Kapsamlı liste hedefi: kişi/personel, kalibrasyon/cihaz, belge/sertifika/kayıt veya Excel çıktısı
    has_domain_target = any(
        k in norm
        for k in (
            *_PERSON_ENTITY_KEYWORDS,
            *_CALIBRATION_KEYWORDS,
            *_ISG_KEYWORDS,
            "belge",
            "sertifika",
            "kayit",
            "liste",
            "sozlesme",
            "muayene",
            "rapor",
            "excel",
            "xlsx",
        )
    )
    return bool(has_domain_target)


def classify_bulk_research_plan(
    user_request: str,
    *,
    explicit_criterion: Optional[str] = None,
) -> dict[str, Any]:
    """Kullanıcı isteğinden yapılandırılmış toplu araştırma planını çıkarır (alana bağımlı sabit kodlama olmadan)."""
    raw = str(user_request or "").strip()
    norm = normalize_turkish(raw.lower().replace("’", "'"))

    # 1. Varlık türü (person / calibration / document_record)
    if any(k in norm for k in _CALIBRATION_KEYWORDS) and not any(k in norm for k in _PERSON_ENTITY_KEYWORDS):
        entity_type = "calibration"
        entity_label = "Cihaz / Kalibrasyon Kaydı"
    elif any(k in norm for k in _PERSON_ENTITY_KEYWORDS) or any(k in norm for k in ("kimler", "adi gecen", "personel")):
        entity_type = "person"
        entity_label = "Kişi / Personel"
    else:
        entity_type = "document_record"
        entity_label = "Belge / Kayıt"

    # 2. Konu / Arama Terimleri
    is_isg_topic = any(k in norm for k in _ISG_KEYWORDS)
    include_pii = bool(
        re.search(r"\b(?:tc\b|tckn|tc\s+kimlik|kimlik\s+no|telefon|cep\s+no|e-?posta|mail)\b", norm)
    )

    # 3. Açık kullanıcı filtreleri (kullanıcı sınırlamadıysa ASLA ilk projeden filtre uydurma!)
    filters: dict[str, Any] = {}
    if not re.search(r"\b(?:tum|butun)\s+projeler", norm):
        proj_m = re.search(
            r"\b([A-Za-zÇĞIİÖŞÜçğıöşü0-9\-]{2,}(?:\s+[A-Za-zÇĞIİÖŞÜçğıöşü0-9\-]{2,}){0,3})\s+(?:projesi(?:ndeki|nde)?|santiyesi(?:ndeki|nde)?)\b",
            raw,
            flags=re.IGNORECASE,
        )
        if proj_m:
            cand_p = _clean_line(proj_m.group(1))
            cand_p_norm = normalize_turkish(cand_p.lower())
            if cand_p_norm not in {"tum", "butun", "her", "ilgili", "bu", "su"}:
                filters["project"] = cand_p
    year_m = re.search(r"\b(20\d{2})\s*(?:yili|yilina|tarihli)\b", norm)
    if year_m:
        filters["year"] = year_m.group(1)

    # 4. Dahil edilme ölçütü ve kapsam netleştirme gereksinimi
    needs_clarification = False
    inclusion_criterion = "all_verified_records"
    criterion_label = "Doğrulanmış tüm ilgili kayıtlar"

    if explicit_criterion:
        inclusion_criterion = str(explicit_criterion)
        if inclusion_criterion == "training_completed":
            criterion_label = "Yalnızca imzalı İSG eğitim katılımı belgelenen kişiler"
        elif inclusion_criterion == "all_isg_records":
            criterion_label = "İSG kayıtlarında adı katılımcı/personel olarak geçenler"
        else:
            criterion_label = f"Özel ölçüt: {explicit_criterion}"
    elif entity_type == "person" and is_isg_topic:
        has_explicit_training_filter = bool(
            re.search(
                r"\b(?:yalniz\w*\s+egitim\w*|egitim\w*\s+(?:tamamla\w*|alan\w*|bitir\w*)|egitim\s+katilim\w*\s+belgelen\w*|sertifika\w*\s+alan\w*)\b",
                norm,
            )
        )
        has_explicit_all_records = bool(
            re.search(
                r"\b(?:katilimci\s*/?\s*personel|adi\s+gecen|tum\s+isg|butun\s+isg|tum\s+personel|genel\s+isg\s+kayit)\b",
                norm,
            )
        )
        if has_explicit_training_filter:
            inclusion_criterion = "training_completed"
            criterion_label = "Yalnızca imzalı İSG eğitim katılımı belgelenen kişiler"
        elif has_explicit_all_records:
            inclusion_criterion = "all_isg_records"
            criterion_label = "İSG kayıtlarında adı katılımcı/personel olarak geçenler"
        elif re.search(r"\b(?:isg\s+icin\s+kayitli|isg\s+kayitli)\b", norm):
            # "İSG için kayıtlı kişiler" niyeti iki anlama gelebilir -> başta TEK soru kartı aç!
            needs_clarification = True
            inclusion_criterion = "all_isg_records"
            criterion_label = "Kapsam seçimi bekleniyor"
        else:
            inclusion_criterion = "all_isg_records"
            criterion_label = "İSG kayıtlarında adı katılımcı/personel olarak geçenler"
    elif entity_type == "calibration":
        inclusion_criterion = "calibration_records"
        criterion_label = "Doğrulanmış cihaz kalibrasyon belgeleri ve kayıtları"

    # 5. İstenen çıktı türü ve sütunlar
    output_type = "xlsx" if any(w in norm for w in ("excel", "xlsx", "tablo")) else "xlsx"
    requested_columns = _default_columns_for_entity(entity_type, include_pii=include_pii)

    # 6. Sorgu genişletme anahtar terimleri (FTS5 ve hücre taraması için)
    topic_terms = _build_search_terms(raw, entity_type=entity_type, is_isg=is_isg_topic)

    return {
        "user_request": raw,
        "entity_type": entity_type,
        "entity_type_label": entity_label,
        "is_isg_topic": is_isg_topic,
        "inclusion_criterion": inclusion_criterion,
        "criterion_label": criterion_label,
        "needs_clarification": needs_clarification,
        "filters": filters,
        "include_pii": include_pii,
        "requested_columns": requested_columns,
        "output_type": output_type,
        "search_terms": topic_terms,
    }


def _default_columns_for_entity(entity_type: str, *, include_pii: bool = False) -> list[dict[str, str]]:
    if entity_type == "calibration":
        return [
            {"key": "row_kind", "label": "Satır Türü"},
            {"key": "device_name", "label": "Cihaz / Ekipman"},
            {"key": "serial_no", "label": "Seri / Kod"},
            {"key": "project", "label": "Proje / Şantiye"},
            {"key": "company", "label": "Firma / Laboratuvar"},
            {"key": "status", "label": "Doğrulanan Durum"},
            {"key": "calibration_date", "label": "Kalibrasyon Tarihi"},
            {"key": "expiry_date", "label": "Geçerlilik Tarihi"},
            {"key": "revision", "label": "Revizyon"},
            {"key": "source_doc", "label": "Kaynak Belge"},
            {"key": "source_version", "label": "Sürüm ID"},
            {"key": "source_location", "label": "Konum (Sayfa / Hücre)"},
        ]
    if entity_type == "person":
        cols = [
            {"key": "row_kind", "label": "Satır Türü"},
            {"key": "display_name", "label": "Ad Soyad"},
            {"key": "record_type", "label": "Kayıt Türü"},
            {"key": "project", "label": "Proje / Şantiye"},
            {"key": "company", "label": "Firma"},
            {"key": "status", "label": "Doğrulanan Durum"},
            {"key": "event_date", "label": "Son Belge Tarihi"},
            {"key": "event_count", "label": "Olay Sayısı"},
            {"key": "distinguishing_context", "label": "Ayırt Edici Bağlam / Not"},
            {"key": "source_doc", "label": "Kaynak Belge"},
            {"key": "source_version", "label": "Sürüm ID"},
            {"key": "source_location", "label": "Konum (Sayfa / Hücre)"},
        ]
        if include_pii:
            cols.insert(2, {"key": "tc_masked", "label": "Kimlik / İletişim"})
        return cols
    return [
        {"key": "row_kind", "label": "Satır Türü"},
        {"key": "display_name", "label": "Kayıt / Belge Adı"},
        {"key": "record_type", "label": "Kayıt Türü"},
        {"key": "project", "label": "Proje / Bağlam"},
        {"key": "company", "label": "Firma / Kurum"},
        {"key": "status", "label": "Doğrulanan Durum"},
        {"key": "event_date", "label": "Belge Tarihi"},
        {"key": "revision", "label": "Revizyon"},
        {"key": "source_doc", "label": "Kaynak Belge"},
        {"key": "source_version", "label": "Sürüm ID"},
        {"key": "source_location", "label": "Konum (Sayfa / Hücre)"},
    ]


def _default_event_columns_for_entity(entity_type: str) -> list[dict[str, str]]:
    if entity_type == "calibration":
        return [
            {"key": "row_kind", "label": "Satır Türü"},
            {"key": "device_name", "label": "Cihaz / Ekipman"},
            {"key": "serial_no", "label": "Seri / Kod"},
            {"key": "project", "label": "Proje / Şantiye"},
            {"key": "event_date", "label": "Kalibrasyon Tarihi"},
            {"key": "expiry_date", "label": "Geçerlilik Tarihi"},
            {"key": "revision", "label": "Revizyon"},
            {"key": "status", "label": "Durum"},
            {"key": "source_doc", "label": "Kaynak Belge"},
            {"key": "source_version", "label": "Sürüm ID"},
            {"key": "source_location", "label": "Konum (Sayfa / Hücre)"},
        ]
    if entity_type == "person":
        return [
            {"key": "row_kind", "label": "Satır Türü"},
            {"key": "display_name", "label": "Ad Soyad"},
            {"key": "project", "label": "Proje / Şantiye"},
            {"key": "company", "label": "Firma"},
            {"key": "fact_type", "label": "Olay / Kayıt Türü"},
            {"key": "event_date", "label": "Tarih"},
            {"key": "signature_status", "label": "İmza Durumu"},
            {"key": "status", "label": "Olay Durumu"},
            {"key": "source_doc", "label": "Kaynak Belge"},
            {"key": "source_version", "label": "Sürüm ID"},
            {"key": "source_location", "label": "Konum (Sayfa / Hücre)"},
        ]
    return []


def _build_search_terms(user_request: str, *, entity_type: str, is_isg: bool) -> list[str]:
    norm = normalize_turkish(str(user_request or "").lower())
    stop = {
        "bana", "icin", "kayitli", "kisileri", "listele", "ve", "excel", "olarak",
        "kaydet", "tum", "butun", "projelerdeki", "belgelerini", "belgeleri", "dokumunu",
        "cikar", "hazirla", "lutfen", "bir", "ile", "olan", "olanlari", "arsivdeki",
        "xlsx", "masaustune", "dosya", "olustur", "rapor",
    }
    raw_tokens = [t for t in re.findall(r"[a-z0-9]{2,}", norm) if t not in stop]
    terms: list[str] = list(raw_tokens)
    if is_isg:
        terms.extend([
            "isg",
            "egitim",
            "oryantasyon",
            "katilim",
            "personel",
            "sertifika",
            "saglik",
            "sgk",
        ])
    elif entity_type == "calibration":
        terms.extend([
            "kalibrasyon",
            "kalibre",
            "sertifika",
            "cihaz",
            "ekipman",
            "olcum",
            "muayene",
            "gecerlilik",
        ])
    elif entity_type == "person":
        terms.extend(["personel", "katilimci", "ad soyad", "egitim", "liste"])
    return list(dict.fromkeys(terms))


class BulkResearchService:
    """Kapsamlı toplu arşiv araştırma, kalıcı devam ve doğrulanmış Excel teslim servisi."""

    def __init__(
        self,
        catalog: CatalogModel,
        *,
        task_registry: Optional[TaskRegistryService] = None,
        export_dir: Optional[Path] = None,
        desktop_dir: Optional[Path] = None,
        work_root: Optional[Path] = None,
        official_doc_service: Any = None,
        provider: Any = None,
        ollama: Any = None,
    ) -> None:
        self.catalog = catalog
        self.task_registry = task_registry or TaskRegistryService(catalog)
        db_path = getattr(catalog, "db_path", ":memory:")
        if db_path and str(db_path) != ":memory:":
            base_work = Path(db_path).resolve().parent
        else:
            base_work = Path.cwd() / "work"
        self.export_dir = Path(export_dir) if export_dir else (base_work / "exports")
        self.desktop_dir = Path(desktop_dir) if desktop_dir else resolve_user_desktop_dir()
        self.work_root = Path(work_root) if work_root else (base_work / "bulk_runs")
        self.official_doc_service = official_doc_service
        self.provider = provider
        self.ollama = ollama

    def set_official_doc_service(self, official_doc_service: Any) -> None:
        self.official_doc_service = official_doc_service

    # ------------------------------------------------------------------
    # Doküman keşfi (50 sınırı yok, sayfalı ve kararlı sıra)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_doc_unreadable(doc: dict[str, Any]) -> bool:
        hs = str(doc.get("health_status") or "").strip().lower()
        if hs and hs not in {"healthy", "ok", "indexed"}:
            return True
        if int(doc.get("is_indexed") or 0) == 0:
            # Hiç metin veya hücre kaydı yoksa okunamamış/indekslenmemiş kabul edilir
            did = int(doc.get("doc_id") or doc.get("id") or 0)
            return did > 0
        return False

    def _discover_candidate_documents(
        self,
        *,
        plan: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Erişilebilir tüm katalogda sayfalı olarak aday belgeleri keşfeder (50 sınırı yok)."""
        search_terms = list(plan.get("search_terms") or [])
        fts_queries = [" ".join(search_terms[:6])] + [t for t in search_terms[:12]]
        fts_scores = self.catalog.search_fts5_doc_ids(fts_queries, limit=10000)
        cell_scores = self.catalog.search_cells_doc_ids(search_terms, limit=10000)

        norm_req = normalize_turkish(str(plan.get("user_request") or "").lower())
        broad_scan = bool(re.search(r"\b(?:tum|butun)\b", norm_req))
        is_isg = bool(plan.get("is_isg_topic"))
        entity_type = str(plan.get("entity_type") or "document_record")

        candidates: list[dict[str, Any]] = []
        after_id = 0
        while True:
            page = self.catalog.list_accessible_documents_page(after_doc_id=after_id, limit=100)
            if not page:
                break
            after_id = int(page[-1]["doc_id"])
            for doc in page:
                did = int(doc["doc_id"])
                fname = str(doc.get("file_name") or "")
                cat = str(doc.get("category") or "")
                sdetail = str(doc.get("status_detail") or "")
                meta_norm = normalize_turkish(f"{fname} {cat} {sdetail}".lower())

                term_hits = sum(1 for t in search_terms if t and t in meta_norm)
                fts_sc = fts_scores.get(did, 0.0)
                cell_sc = cell_scores.get(did, 0.0)
                hs = str(doc.get("health_status") or "healthy").strip().lower()

                has_content = False
                if int(doc.get("is_indexed") or 0) == 1:
                    has_content = True
                else:
                    # İndekslenmemiş bile olsa chunks veya cells var mı kontrol et
                    has_chunks = bool(self.catalog.get_document_chunks_page(did, doc.get("version_id"), limit=1))
                    has_cells = bool(self.catalog.get_document_cells_page(did, doc.get("version_id"), limit=1))
                    has_content = has_chunks or has_cells

                is_unreadable = (hs not in {"healthy", "ok", "indexed"}) or (not has_content)

                # Okunamayan / indekslenmemiş belge ilgili veya kapsam içi olabilir -> açıkça kuyruğa al
                unreadable_relevant = is_unreadable and (
                    term_hits > 0
                    or broad_scan
                    or any(k in meta_norm for k in ("okunamayan", "bozuk", "tarama", "ek", "belge", "isg", "kalibrasyon", "egitim", "personel"))
                )

                # Ayrıca İSG/kalibrasyon gibi konularda aday olabilecek doküman türleri
                domain_name_hit = False
                if is_isg and any(k in meta_norm for k in ("isg", "egitim", "oryantasyon", "sgk", "ise giris", "personel", "katilim", "sablon", "prosedur")):
                    domain_name_hit = True
                elif entity_type == "calibration" and any(k in meta_norm for k in ("kalibrasyon", "kalibre", "cihaz", "ekipman", "sertifika", "muayene")):
                    domain_name_hit = True

                if fts_sc > 0 or cell_sc > 0 or term_hits > 0 or domain_name_hit or unreadable_relevant:
                    if term_hits > 0 or domain_name_hit:
                        dsrc = "filename+fts" if fts_sc > 0 else "filename"
                    elif cell_sc > 0:
                        dsrc = "cells"
                    elif fts_sc > 0:
                        dsrc = "fts5"
                    else:
                        dsrc = "unreadable_audit"
                    prio = round(fts_sc + cell_sc + term_hits * 1.5 + (0.5 if domain_name_hit else 0.0), 4)
                    candidates.append(
                        {
                            "doc_id": did,
                            "version_id": doc.get("version_id"),
                            "sha256": doc.get("sha256"),
                            "file_name": fname,
                            "health_status": hs or "healthy",
                            "discovery_source": dsrc,
                            "priority_score": prio,
                            "scan_status": "pending",
                            "error_reason": str(doc.get("status_detail") or "") if is_unreadable else None,
                        }
                    )
        return candidates

    # ------------------------------------------------------------------
    # Belge İçi Yapısal Çıkarım (Excel Satırları + PDF/Metin Parçaları)
    # ------------------------------------------------------------------

    @staticmethod
    def _infer_doc_context(file_name: str, header_text: str) -> dict[str, Any]:
        blob = normalize_turkish(f"{file_name} {header_text}".lower())
        fn_norm = normalize_turkish(file_name.lower())

        is_template = bool(
            any(m in blob for m in ("bos form", "bos sablon", "ornek sablon", "sample template", "ornek form", "taslak form"))
            or any(m in fn_norm for m in ("bos_form", "bos-form", "sablon", "template", "bos_sablon"))
        )
        is_procedure = bool(any(m in fn_norm for m in ("prosedur", "talimat", "yonetmelik", "kilavuz")))

        if any(m in blob for m in ("kalibrasyon", "kalibre", "olcum cihazi", "cihaz kalibrasyon")):
            doc_cat = "calibration_cert"
        elif any(m in fn_norm for m in ("sgk", "ise_giris", "ise-giris", "sigortali")) or (
            any(m in blob for m in ("sgk ise giris", "sigortali ise giris bildirgesi", "4a tescil"))
            and "egitim" not in blob
            and "isg" not in blob
        ):
            doc_cat = "sgk_entry"
        elif any(m in blob for m in ("egitim", "oryantasyon", "katilim formu", "katilim listesi", "temel isg", "egitim sertifika")):
            doc_cat = "isg_training"
        elif any(m in blob for m in ("isg", "saglik gozetimi", "personel listesi", "icmal")):
            doc_cat = "isg_roster"
        else:
            doc_cat = "generic_record"

        # İmza durumu (belge geneli — satırda ayrı imza kolonu varsa o önceliklidir)
        doc_signed: Optional[bool] = None
        if any(m in blob for m in ("imzasiz", "imza yok", "onaylanmamis", "imza: yok", "imza: -", "unsigned", "imzasız")):
            doc_signed = False
        elif any(m in blob for m in ("islak imzali", "e-imzali", "imzali", "imzalanmistir", "katilimci imzasi: var", "onaylandi")):
            doc_signed = True

        # Proje / Firma / Tarih / Revizyon üstbilgisi
        proj = ""
        m_proj = re.search(
            r"(?:proje|santiye|lokasyon)\s*[:\-]\s*([^\n|;]{3,70})",
            header_text,
            flags=re.IGNORECASE,
        )
        if m_proj:
            cand = _clean_line(m_proj.group(1))
            if not _looks_like_placeholder_value(cand):
                proj = cand
        elif "proje" in fn_norm or "santiye" in fn_norm:
            # Dosya adından proje ipucu (örn. proje_a_isg_... -> Proje A)
            mp_fn = re.search(r"(?:proje|santiye)[_\-\s]+([a-z0-9]+)", fn_norm)
            if mp_fn:
                proj = f"Proje {mp_fn.group(1).upper()}"

        comp = ""
        m_comp = re.search(
            r"(?:firma|sirket|isveren|kurum|alt\s*yuklenici)\s*[:\-]\s*([^\n|;]{3,70})",
            header_text,
            flags=re.IGNORECASE,
        )
        if m_comp:
            cand_c = _clean_line(m_comp.group(1))
            if not _looks_like_placeholder_value(cand_c):
                comp = cand_c

        doc_date = ""
        m_dt = re.search(
            r"(?:tarih|egitim\s*tarihi|kalibrasyon\s*tarihi|belge\s*tarihi|duzenleme\s*tarihi)\s*[:\-]\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2})",
            header_text,
            flags=re.IGNORECASE,
        )
        if m_dt:
            doc_date = m_dt.group(1)
        else:
            any_d = _DATE_PAT_RE.search(header_text)
            if any_d:
                doc_date = any_d.group(1)

        exp_date = ""
        m_exp = re.search(
            r"(?:gecerlilik\s*tarihi|bitis\s*tarihi|son\s*gecerlilik|sonraki\s*kalibrasyon)\s*[:\-]\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2})",
            header_text,
            flags=re.IGNORECASE,
        )
        if m_exp:
            exp_date = m_exp.group(1)

        rev = ""
        m_rev = _REV_PAT_RE.search(f"{file_name} {header_text}")
        if m_rev:
            rev = m_rev.group(0).strip()

        return {
            "doc_cat": doc_cat,
            "is_template": is_template,
            "is_procedure": is_procedure,
            "doc_signed": doc_signed,
            "project": proj,
            "company": comp,
            "doc_date": doc_date,
            "expiry_date": exp_date,
            "revision": rev,
        }

    @staticmethod
    def _classify_role_str(role_text: str, *, entity_type: str) -> str:
        norm = normalize_turkish(str(role_text or "").lower())
        if any(k in norm for k in ("egitmen", "egitici", "trainer", "instructor")):
            return "trainer"
        if any(k in norm for k in ("onaylayan", "imza yetkilisi", "yetkili imzaci", "approver", "onay makami")):
            return "approver"
        if any(k in norm for k in ("ornek", "sablon", "taslak", "sample")):
            return "sample"
        if entity_type == "calibration":
            return "device"
        if entity_type == "document_record":
            return "record"
        return "participant"

    @staticmethod
    def _parse_signed_marker(text: str, default_signed: Optional[bool]) -> Optional[bool]:
        norm = normalize_turkish(str(text or "").lower())
        if any(k in norm for k in ("imzasiz", "imza yok", "yok", "hayir", "bekliyor", "onaylanmadi", "eksik imza", "unsigned")):
            return False
        if any(k in norm for k in ("imzali", "var", "evet", "imzalandi", "onaylandi", "✓", "√", "tamamlandi")):
            return True
        return default_signed

    def _extract_from_excel_rows(
        self,
        *,
        doc: dict[str, Any],
        cells: list[dict[str, Any]],
        plan: dict[str, Any],
        doc_ctx: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Excel hücrelerini aynı `(sheet_name, row_index)` satırında birleştirip yapısal kayıt çıkarır."""
        entity_type = str(plan["entity_type"])
        include_pii = bool(plan.get("include_pii"))
        by_row: dict[tuple[str, int], dict[str, str]] = {}
        for c in cells:
            sh = str(c.get("sheet_name") or "Sayfa1")
            r_idx = int(c.get("row_index") or 0)
            hdr = str(c.get("column_header") or f"col_{c.get('col_index') or 0}").strip()
            val = _clean_line(c.get("raw_value"))
            if val:
                by_row.setdefault((sh, r_idx), {})[hdr] = val

        # Sayfa düzeyinde üst bilgi varsa (ilk 3 satırdaki Proje:/Firma:/Tarih:)
        sheet_meta: dict[str, dict[str, str]] = {}
        for (sh, r_idx), rmap in sorted(by_row.items(), key=lambda x: x[0][1]):
            if r_idx <= 4 and len(rmap) <= 3:
                joined = " ".join(f"{k}: {v}" for k, v in rmap.items())
                inferred = self._infer_doc_context(doc["file_name"], joined)
                meta_s = sheet_meta.setdefault(sh, {})
                for mk in ("project", "company", "doc_date", "expiry_date", "revision"):
                    if inferred.get(mk) and not meta_s.get(mk):
                        meta_s[mk] = inferred[mk]

        records: list[dict[str, Any]] = []
        for (sh, r_idx), rmap in sorted(by_row.items(), key=lambda x: (x[0][0], x[0][1])):
            row_blob = " | ".join(f"{k}: {v}" for k, v in rmap.items())
            row_norm = normalize_turkish(row_blob.lower())
            # Başlık satırı tekrarı mı?
            if all(normalize_turkish(k.lower()) == normalize_turkish(v.lower()) for k, v in rmap.items()):
                continue

            s_meta = sheet_meta.get(sh, {})
            name_val = ""
            serial_val = ""
            role_val = ""
            proj_val = s_meta.get("project") or doc_ctx.get("project") or ""
            comp_val = s_meta.get("company") or doc_ctx.get("company") or ""
            date_val = s_meta.get("doc_date") or doc_ctx.get("doc_date") or ""
            exp_val = s_meta.get("expiry_date") or doc_ctx.get("expiry_date") or ""
            rev_val = s_meta.get("revision") or doc_ctx.get("revision") or ""
            status_val = ""
            sig_text = ""
            pii_val = ""

            for hk, hv in rmap.items():
                hkn = normalize_turkish(hk.lower())
                if any(t in hkn for t in ("ad soyad", "adi soyadi", "personel", "katilimci", "calisan", "isim")):
                    name_val = hv
                elif entity_type == "calibration" and any(t in hkn for t in ("cihaz", "ekipman", "olcum", "alet")):
                    name_val = hv
                elif entity_type == "document_record" and not name_val and any(t in hkn for t in ("belge", "konu", "baslik", "kayit")):
                    name_val = hv
                elif any(t in hkn for t in ("seri", "kod", "sertifika no", "cihaz no", "ekipman no")):
                    serial_val = hv
                elif any(t in hkn for t in ("rol", "gorev", "unvan", "pozisyon")):
                    role_val = hv
                elif any(t in hkn for t in ("proje", "santiye", "lokasyon", "yer")):
                    if not _looks_like_placeholder_value(hv):
                        proj_val = hv
                elif any(t in hkn for t in ("firma", "sirket", "isveren", "kurum", "laboratuvar")):
                    if not _looks_like_placeholder_value(hv):
                        comp_val = hv
                elif any(t in hkn for t in ("gecerlilik", "bitis", "son tarih", "sonraki kalibrasyon")):
                    exp_val = hv
                elif any(t in hkn for t in ("tarih", "egitim tar", "kalibrasyon tar")):
                    date_val = hv
                elif any(t in hkn for t in ("revizyon", "rev", "surum")):
                    rev_val = hv
                elif any(t in hkn for t in ("imza",)):
                    sig_text = hv
                elif any(t in hkn for t in ("durum", "sonuc", "egitim dur", "kalibrasyon dur", "onay")):
                    status_val = hv
                elif include_pii and any(t in hkn for t in ("tc", "kimlik", "telefon", "eposta", "mail")):
                    pii_val = hv

            if not name_val and entity_type == "person":
                # Bazen ilk metin kolonu isim olabilir
                for hk, hv in rmap.items():
                    if _looks_like_person_name(hv):
                        name_val = hv
                        break

            if not name_val or _looks_like_placeholder_value(name_val):
                continue
            if entity_type == "person" and not _looks_like_person_name(name_val):
                continue

            is_row_template = bool(
                doc_ctx.get("is_template")
                or doc_ctx.get("is_procedure")
                or any(m in row_norm for m in ("ornek", "sablon", "taslak", "sample"))
            )
            role_in_doc = self._classify_role_str(role_val, entity_type=entity_type)
            if is_row_template:
                role_in_doc = "sample"

            row_signed = self._parse_signed_marker(f"{sig_text} {status_val}", doc_ctx.get("doc_signed"))
            fact_type = doc_ctx.get("doc_cat") or "generic_record"
            if any(k in row_norm for k in ("sgk", "ise giris")) and "egitim" not in row_norm and "isg" not in row_norm:
                fact_type = "sgk_entry"
            elif any(k in row_norm for k in ("kalibrasyon", "kalibre")) or entity_type == "calibration":
                fact_type = "calibration_cert"
            elif any(k in row_norm for k in ("egitim", "oryantasyon", "katilim", "sertifika")):
                fact_type = "isg_training"

            records.append(
                {
                    "display_name": name_val,
                    "serial_no": serial_val,
                    "pii_value": pii_val,
                    "role_in_doc": role_in_doc,
                    "fact_type": fact_type,
                    "fact_value": status_val or role_val or doc["file_name"],
                    "event_date": date_val,
                    "expiry_date": exp_val,
                    "revision": rev_val,
                    "project_or_site": proj_val,
                    "company_name": comp_val,
                    "is_signed": row_signed,
                    "is_template_or_blank": is_row_template,
                    "location_label": f"{sh}!Satır {r_idx}",
                    "page_number": None,
                    "sheet_name": sh,
                    "row_index": r_idx,
                    "section_title": None,
                    "excerpt": row_blob[:320],
                }
            )
        return records

    def _extract_from_text_chunks(
        self,
        *,
        doc: dict[str, Any],
        chunks: list[dict[str, Any]],
        plan: dict[str, Any],
        doc_ctx: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """PDF/Word/Metin parçalarından kişi/cihaz/kayıt satırlarını ve kanıt pasajlarını çıkarır."""
        entity_type = str(plan["entity_type"])
        include_pii = bool(plan.get("include_pii"))
        records: list[dict[str, Any]] = []

        for ch in chunks:
            raw_txt = str(ch.get("text") or "")
            if not raw_txt.strip():
                continue
            pnum = ch.get("page_number")
            sec_title = str(ch.get("section_title") or "").strip() or None
            chunk_idx = int(ch.get("chunk_index") or 0)
            loc_base = f"Sayfa {pnum}" if pnum else (sec_title or f"Bölüm #{chunk_idx + 1}")

            # Parça düzeyinde proje / firma / tarih bağlamı
            chunk_ctx = self._infer_doc_context(doc["file_name"], raw_txt[:900])
            def_proj = chunk_ctx.get("project") or doc_ctx.get("project") or ""
            def_comp = chunk_ctx.get("company") or doc_ctx.get("company") or ""
            def_date = chunk_ctx.get("doc_date") or doc_ctx.get("doc_date") or ""
            def_exp = chunk_ctx.get("expiry_date") or doc_ctx.get("expiry_date") or ""
            def_rev = chunk_ctx.get("revision") or doc_ctx.get("revision") or ""
            def_signed = chunk_ctx.get("doc_signed") if chunk_ctx.get("doc_signed") is not None else doc_ctx.get("doc_signed")

            lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
            matched_in_chunk = False

            for line_no, line in enumerate(lines, start=1):
                l_norm = normalize_turkish(line.lower())
                if _looks_like_placeholder_value(line):
                    continue

                is_line_template = bool(
                    doc_ctx.get("is_template")
                    or doc_ctx.get("is_procedure")
                    or re.search(r"\b(?:ornek|ornegin|sablon|taslak|sample)\b", l_norm)
                )

                # Satır bazlı tarih / geçerlilik / proje / firma / imza ayrıştırma
                dates_in_line = _DATE_PAT_RE.findall(line)
                line_date = dates_in_line[0] if dates_in_line else def_date
                line_exp = dates_in_line[1] if len(dates_in_line) >= 2 else def_exp
                m_exp_l = re.search(r"(?:gecerlilik|bitis|son\s*gecerlilik)\s*[:\-]\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2})", line, flags=re.IGNORECASE)
                if m_exp_l:
                    line_exp = m_exp_l.group(1)
                m_proj_l = re.search(r"(?:proje|santiye)\s*[:\-]\s*([^|;\n,]{2,60})", line, flags=re.IGNORECASE)
                line_proj = _clean_line(m_proj_l.group(1)) if m_proj_l and not _looks_like_placeholder_value(m_proj_l.group(1)) else def_proj
                m_comp_l = re.search(r"(?:firma|sirket|isveren|kurum|laboratuvar)\s*[:\-]\s*([^|;\n,]{2,60})", line, flags=re.IGNORECASE)
                line_comp = _clean_line(m_comp_l.group(1)) if m_comp_l and not _looks_like_placeholder_value(m_comp_l.group(1)) else def_comp
                m_rev_l = _REV_PAT_RE.search(line)
                line_rev = m_rev_l.group(0).strip() if m_rev_l else def_rev
                line_signed = self._parse_signed_marker(line, def_signed)

                if entity_type == "person":
                    # 1) Açık etiketli satır: "Katılımcı: ...", "Eğitmen: ...", "Onaylayan: ...", "Adı Soyadı: ...", "Personel: ..."
                    m_lbl = re.match(
                        r"^(?:\d+[.)]\s*|[-*•]\s*)?(kat[ıi]l[ıi]mc[ıi]|personel|ad[ıi]\s*soyad[ıi]|ad\s*soyad|çalışan|calisan|[ıi]şçi|isci|e[ğg]itmen|egitici|onaylayan|imza\s*yetkilisi|yetkili)\s*[:\-]\s*([^|;\n]{4,70})",
                        line,
                        flags=re.IGNORECASE,
                    )
                    if m_lbl:
                        role_kw = m_lbl.group(1)
                        cand_part = re.split(r"\s*[|(]\s*|\s+-\s+", m_lbl.group(2))[0].strip()
                        if _looks_like_person_name(cand_part):
                            matched_in_chunk = True
                            role_in_doc = self._classify_role_str(role_kw, entity_type="person")
                            if is_line_template:
                                role_in_doc = "sample"
                            fact_type = doc_ctx.get("doc_cat") or "isg_roster"
                            if "sgk" in l_norm or "ise giris" in l_norm:
                                fact_type = "sgk_entry"
                            elif any(k in l_norm for k in ("egitim", "oryantasyon", "katilim", "sertifika", "tamamla")):
                                fact_type = "isg_training"
                            records.append(
                                {
                                    "display_name": cand_part,
                                    "serial_no": "",
                                    "pii_value": "",
                                    "role_in_doc": role_in_doc,
                                    "fact_type": fact_type,
                                    "fact_value": line[:180],
                                    "event_date": line_date,
                                    "expiry_date": line_exp,
                                    "revision": line_rev,
                                    "project_or_site": line_proj,
                                    "company_name": line_comp,
                                    "is_signed": line_signed,
                                    "is_template_or_blank": is_line_template,
                                    "location_label": f"{loc_base} · St.{line_no}",
                                    "page_number": pnum,
                                    "sheet_name": None,
                                    "row_index": line_no,
                                    "section_title": sec_title,
                                    "excerpt": line[:320],
                                }
                            )
                            continue

                    # 2) Pipe / noktalı virgül / numaralı liste satırı
                    if "|" in line or ";" in line or re.match(r"^(?:\d+[.)]|[-*•])\s+", line):
                        stripped_line = re.sub(r"^(?:\d+[.)]|[-*•])\s*", "", line).strip()
                        parts = [p.strip() for p in re.split(r"\s*[|;]\s*|\s+-\s+", stripped_line) if p.strip()]
                        name_cand = ""
                        role_hint = ""
                        for p in parts:
                            clean_p = re.sub(r"^(?:ad[ıi]?\s*soyad[ıi]?|personel|kat[ıi]l[ıi]mc[ıi])\s*[:\-]\s*", "", p, flags=re.IGNORECASE).strip()
                            if not name_cand and _looks_like_person_name(clean_p):
                                name_cand = clean_p
                            elif any(rk in normalize_turkish(p.lower()) for rk in ("egitmen", "onaylayan", "katilimci", "yetkili", "ornek", "sablon")):
                                role_hint = p
                        if name_cand:
                            matched_in_chunk = True
                            role_in_doc = self._classify_role_str(role_hint or line, entity_type="person")
                            if is_line_template:
                                role_in_doc = "sample"
                            fact_type = doc_ctx.get("doc_cat") or "isg_roster"
                            if "sgk" in l_norm or "ise giris" in l_norm:
                                fact_type = "sgk_entry"
                            elif any(k in l_norm for k in ("egitim", "oryantasyon", "katilim", "sertifika", "tamamla")):
                                fact_type = "isg_training"
                            records.append(
                                {
                                    "display_name": name_cand,
                                    "serial_no": "",
                                    "pii_value": "",
                                    "role_in_doc": role_in_doc,
                                    "fact_type": fact_type,
                                    "fact_value": line[:180],
                                    "event_date": line_date,
                                    "expiry_date": line_exp,
                                    "revision": line_rev,
                                    "project_or_site": line_proj,
                                    "company_name": line_comp,
                                    "is_signed": line_signed,
                                    "is_template_or_blank": is_line_template,
                                    "location_label": f"{loc_base} · St.{line_no}",
                                    "page_number": pnum,
                                    "sheet_name": None,
                                    "row_index": line_no,
                                    "section_title": sec_title,
                                    "excerpt": line[:320],
                                }
                            )
                            continue

                    # 3) Düz anlatı cümlesindeki kişi kalıbı: "Ahmet Yılmaz adlı çalışan ..." / "İsim Soyisim (Katılımcı...)"
                    m_nar = re.findall(
                        r"\b([A-ZÇĞIİÖŞÜ][a-zçğıöşü]{1,20}\s+[A-ZÇĞIİÖŞÜ][a-zçğıöşüA-ZÇĞIİÖŞÜ]{1,22}(?:\s+[A-ZÇĞIİÖŞÜ][a-zçğıöşü]{1,20})?)\b",
                        line,
                    )
                    for cand_n in m_nar:
                        if not _looks_like_person_name(cand_n):
                            continue
                        # Cümlede eğitim / katılımcı / İSG / SGK / eğitmen / onaylayan / örnek bağlamı varsa çıkar
                        if any(
                            k in l_norm
                            for k in ("egitim", "katilim", "personel", "isg", "oryantasyon", "sgk", "ise giris", "egitmen", "onaylayan", "ornek", "sablon", "sertifika")
                        ):
                            matched_in_chunk = True
                            role_in_doc = "participant"
                            # Rol yalnızca ilgili isme yakın bağlamda mı kontrol et
                            idx_n = line.find(cand_n)
                            near = normalize_turkish(line[max(0, idx_n - 25) : idx_n + len(cand_n) + 35].lower())
                            if any(k in near for k in ("egitmen", "egitici", "trainer")):
                                role_in_doc = "trainer"
                            elif any(k in near for k in ("onaylayan", "yetkili", "imza yetk")):
                                role_in_doc = "approver"
                            elif is_line_template or any(k in near for k in ("ornek", "sablon", "taslak")):
                                role_in_doc = "sample"
                            fact_type = doc_ctx.get("doc_cat") or "isg_roster"
                            if "sgk" in l_norm or "ise giris" in l_norm:
                                fact_type = "sgk_entry"
                            elif any(k in l_norm for k in ("egitim", "oryantasyon", "katilim", "sertifika", "tamamla")):
                                fact_type = "isg_training"
                            records.append(
                                {
                                    "display_name": cand_n,
                                    "serial_no": "",
                                    "pii_value": "",
                                    "role_in_doc": role_in_doc,
                                    "fact_type": fact_type,
                                    "fact_value": line[:180],
                                    "event_date": line_date,
                                    "expiry_date": line_exp,
                                    "revision": line_rev,
                                    "project_or_site": line_proj,
                                    "company_name": line_comp,
                                    "is_signed": line_signed,
                                    "is_template_or_blank": is_line_template or (role_in_doc == "sample"),
                                    "location_label": f"{loc_base} · St.{line_no}",
                                    "page_number": pnum,
                                    "sheet_name": None,
                                    "row_index": line_no,
                                    "section_title": sec_title,
                                    "excerpt": line[:320],
                                }
                            )

                elif entity_type == "calibration":
                    m_dev = re.match(
                        r"^(?:\d+[.)]\s*|[-*•]\s*)?(?:cihaz(?:\s*ad[ıi])?|ekipman(?:\s*ad[ıi])?|alet)\s*[:\-]\s*([^|;\n]{3,90})",
                        line,
                        flags=re.IGNORECASE,
                    )
                    if m_dev:
                        dev_name = _clean_line(m_dev.group(1))
                        if not _looks_like_placeholder_value(dev_name):
                            matched_in_chunk = True
                            m_ser = re.search(r"(?:seri\s*(?:no|numarası)|kod|sertifika\s*no)\s*[:\-]\s*([A-Za-z0-9\-_/]+)", raw_txt, flags=re.IGNORECASE)
                            ser_no = m_ser.group(1).strip() if m_ser else ""
                            records.append(
                                {
                                    "display_name": dev_name,
                                    "serial_no": ser_no,
                                    "pii_value": "",
                                    "role_in_doc": "sample" if is_line_template else "device",
                                    "fact_type": "calibration_cert",
                                    "fact_value": raw_txt[:220],
                                    "event_date": line_date,
                                    "expiry_date": line_exp,
                                    "revision": line_rev,
                                    "project_or_site": line_proj,
                                    "company_name": line_comp,
                                    "is_signed": line_signed,
                                    "is_template_or_blank": is_line_template,
                                    "location_label": f"{loc_base} · St.{line_no}",
                                    "page_number": pnum,
                                    "sheet_name": None,
                                    "row_index": line_no,
                                    "section_title": sec_title,
                                    "excerpt": line[:320],
                                }
                            )
                    elif "|" in line and any(k in l_norm for k in ("kalibrasyon", "cihaz", "terazi", "manometre", "kumpas", "ekipman")):
                        parts = [p.strip() for p in line.split("|") if p.strip()]
                        dev_cand = parts[0]
                        if dev_cand and not _looks_like_placeholder_value(dev_cand) and "cihaz" not in normalize_turkish(dev_cand.lower()):
                            matched_in_chunk = True
                            ser_cand = parts[1] if len(parts) > 1 and re.match(r"^[A-Za-z0-9\-_]{3,24}$", parts[1]) else ""
                            records.append(
                                {
                                    "display_name": dev_cand,
                                    "serial_no": ser_cand,
                                    "pii_value": "",
                                    "role_in_doc": "sample" if is_line_template else "device",
                                    "fact_type": "calibration_cert",
                                    "fact_value": line[:200],
                                    "event_date": line_date,
                                    "expiry_date": line_exp,
                                    "revision": line_rev,
                                    "project_or_site": line_proj,
                                    "company_name": line_comp,
                                    "is_signed": line_signed,
                                    "is_template_or_blank": is_line_template,
                                    "location_label": f"{loc_base} · St.{line_no}",
                                    "page_number": pnum,
                                    "sheet_name": None,
                                    "row_index": line_no,
                                    "section_title": sec_title,
                                    "excerpt": line[:320],
                                }
                            )

                elif entity_type == "document_record" and not matched_in_chunk:
                    if line_no == 1 and len(line) >= 5:
                        matched_in_chunk = True
                        records.append(
                            {
                                "display_name": doc["file_name"],
                                "serial_no": "",
                                "pii_value": "",
                                "role_in_doc": "sample" if is_line_template else "record",
                                "fact_type": doc_ctx.get("doc_cat") or "generic_record",
                                "fact_value": line[:180],
                                "event_date": line_date,
                                "expiry_date": line_exp,
                                "revision": line_rev,
                                "project_or_site": line_proj,
                                "company_name": line_comp,
                                "is_signed": line_signed,
                                "is_template_or_blank": is_line_template,
                                "location_label": loc_base,
                                "page_number": pnum,
                                "sheet_name": None,
                                "row_index": 1,
                                "section_title": sec_title,
                                "excerpt": raw_txt[:320],
                            }
                        )

            # Kalibrasyon belgesi tek cihaz anlatısıysa ancak satır etiketlemesi yoksa parça bazında yakala
            if entity_type == "calibration" and not matched_in_chunk and any(
                k in normalize_turkish(raw_txt.lower()) for k in ("kalibrasyon", "kalibre", "sertifika")
            ):
                m_cdev = re.search(
                    r"(?:cihaz(?:\s*ad[ıi])?|ekipman)\s*[:\-]\s*([^\n|;]{3,80})",
                    raw_txt,
                    flags=re.IGNORECASE,
                )
                dev_name = _clean_line(m_cdev.group(1)) if m_cdev else Path(doc["file_name"]).stem
                m_ser = re.search(r"(?:seri\s*no|kod|sertifika\s*no)\s*[:\-]\s*([A-Za-z0-9\-_/]+)", raw_txt, flags=re.IGNORECASE)
                records.append(
                    {
                        "display_name": dev_name,
                        "serial_no": m_ser.group(1).strip() if m_ser else "",
                        "pii_value": "",
                        "role_in_doc": "sample" if doc_ctx.get("is_template") else "device",
                        "fact_type": "calibration_cert",
                        "fact_value": raw_txt[:220],
                        "event_date": def_date,
                        "expiry_date": def_exp,
                        "revision": def_rev,
                        "project_or_site": def_proj,
                        "company_name": def_comp,
                        "is_signed": def_signed,
                        "is_template_or_blank": bool(doc_ctx.get("is_template")),
                        "location_label": loc_base,
                        "page_number": pnum,
                        "sheet_name": None,
                        "row_index": 1,
                        "section_title": sec_title,
                        "excerpt": raw_txt[:320],
                    }
                )

        return records

    def _process_single_queued_document(
        self,
        *,
        task_id: str,
        q_item: dict[str, Any],
        plan: dict[str, Any],
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, Any]:
        """Tek bir aday belgeyi sürümüne bağlı sayfalı olarak tarar ve geçici görev deposuna yazar."""
        doc_id = int(q_item["doc_id"])
        doc = self.catalog.get_document_by_id(doc_id)
        if not doc or int(doc.get("is_deleted") or 0) == 1:
            self.catalog.update_bulk_queue_item(
                task_id,
                doc_id,
                scan_status="skipped",
                error_reason="Belge katalogdan silinmiş veya erişilemiyor.",
            )
            return {"status": "skipped", "extracted": 0}

        ver_info = (
            self.catalog.get_searchable_document_version(doc_id)
            if hasattr(self.catalog, "get_searchable_document_version")
            else self.catalog.get_active_document_version(doc_id)
        )
        version_id = int(ver_info["id"]) if ver_info else None
        if version_id is None and str(doc.get("vector_status") or "") != "activation_pending":
            version_id = q_item.get("version_id")
        hs = str(doc.get("health_status") or "healthy").strip().lower()

        # Sürüm uyumu kontrolü (belge tarama sırasında değiştiyse sessizce karıştırma!)
        expected_vid = q_item.get("version_id")
        if expected_vid is not None and version_id is not None and int(expected_vid) != int(version_id):
            version_id = int(version_id)

        first_chunks = self.catalog.get_document_chunks_page(doc_id, version_id, after_chunk_index=-1, limit=5)
        first_cells = self.catalog.get_document_cells_page(doc_id, version_id, after_id=0, limit=5)
        if hs not in {"healthy", "ok", "indexed"} or (not first_chunks and not first_cells):
            reason = str(doc.get("status_detail") or "").strip() or (
                f"Belge sağlık durumu '{hs}'" if hs not in {"healthy", "ok", "indexed"} else "OCR/metin içeriği yok veya henüz indekslenmemiş"
            )
            self.catalog.update_bulk_queue_item(
                task_id,
                doc_id,
                scan_status="unreadable",
                error_reason=reason,
                version_id=version_id,
            )
            return {"status": "unreadable", "extracted": 0, "reason": reason}

        self.catalog.update_bulk_queue_item(
            task_id,
            doc_id,
            scan_status="processing",
            version_id=version_id,
        )

        # Üstbilgi metni (sürüm başına bir kez bağlam çıkarımı)
        header_sample = "\n".join(str(c.get("text") or "")[:600] for c in first_chunks[:2])
        if not header_sample and first_cells:
            header_sample = " ".join(f"{c.get('column_header') or ''}: {c.get('raw_value') or ''}" for c in first_cells[:10])
        doc_ctx = self._infer_doc_context(doc["file_name"], header_sample)

        total_extracted = 0
        locations: list[str] = []
        last_offset = int(q_item.get("last_offset") or 0)

        # 1) Excel hücreleri (sayfalı okuma)
        if first_cells:
            all_doc_cells: list[dict[str, Any]] = []
            after_cell_id = 0
            while True:
                if cancel_event and cancel_event.is_set():
                    return {"status": "interrupted", "extracted": total_extracted}
                c_page = self.catalog.get_document_cells_page(doc_id, version_id, after_id=after_cell_id, limit=500)
                if not c_page:
                    break
                after_cell_id = int(c_page[-1]["id"])
                all_doc_cells.extend(c_page)
            extracted_rows = self._extract_from_excel_rows(
                doc=doc,
                cells=all_doc_cells,
                plan=plan,
                doc_ctx=doc_ctx,
            )
            total_extracted += self._persist_extracted_records(
                task_id=task_id,
                doc=doc,
                version_id=version_id,
                records=extracted_rows,
                plan=plan,
                locations_out=locations,
            )

        # 2) Metin parçaları (kaldığı chunk_index'ten sayfalı okuma)
        if first_chunks:
            after_chunk = last_offset - 1 if last_offset > 0 else -1
            while True:
                if cancel_event and cancel_event.is_set():
                    return {"status": "interrupted", "extracted": total_extracted}
                ch_page = self.catalog.get_document_chunks_page(
                    doc_id,
                    version_id,
                    after_chunk_index=after_chunk,
                    limit=25,
                )
                if not ch_page:
                    break
                extracted_chunk_recs = self._extract_from_text_chunks(
                    doc=doc,
                    chunks=ch_page,
                    plan=plan,
                    doc_ctx=doc_ctx,
                )
                total_extracted += self._persist_extracted_records(
                    task_id=task_id,
                    doc=doc,
                    version_id=version_id,
                    records=extracted_chunk_recs,
                    plan=plan,
                    locations_out=locations,
                )
                after_chunk = int(ch_page[-1]["chunk_index"])
                self.catalog.update_bulk_queue_item(
                    task_id,
                    doc_id,
                    last_offset=after_chunk + 1,
                )

        loc_summary = ", ".join(list(dict.fromkeys(locations))[:6])
        self.catalog.update_bulk_queue_item(
            task_id,
            doc_id,
            scan_status="done",
            extracted_count=int(q_item.get("extracted_count") or 0) + total_extracted,
            locations_summary=loc_summary,
            version_id=version_id,
        )
        return {"status": "done", "extracted": total_extracted}

    @staticmethod
    def _build_candidate_key(
        *,
        entity_type: str,
        display_name: str,
        serial_no: str,
        project_or_site: str,
        company_name: str,
    ) -> str:
        norm_name = normalize_turkish(_clean_line(display_name).lower())
        norm_proj = normalize_turkish(_clean_line(project_or_site).lower()) or "_unspecified_"
        norm_comp = normalize_turkish(_clean_line(company_name).lower()) or "_unspecified_"
        norm_ser = normalize_turkish(_clean_line(serial_no).lower())
        if entity_type == "calibration":
            return f"calib::{norm_name}::{norm_ser or norm_proj}"
        if entity_type == "person":
            return f"person::{norm_name}::{norm_proj}::{norm_comp}"
        return f"rec::{norm_name}::{norm_proj}"

    def _persist_extracted_records(
        self,
        *,
        task_id: str,
        doc: dict[str, Any],
        version_id: Optional[int],
        records: list[dict[str, Any]],
        plan: dict[str, Any],
        locations_out: list[str],
    ) -> int:
        entity_type = str(plan["entity_type"])
        filters = dict(plan.get("filters") or {})
        proj_filter = normalize_turkish(str(filters.get("project") or "").lower())
        year_filter = str(filters.get("year") or "").strip()

        added = 0
        for rec in records:
            if proj_filter:
                rec_p = normalize_turkish(str(rec.get("project_or_site") or "").lower())
                if rec_p and proj_filter not in rec_p:
                    continue
            if year_filter:
                rec_d = str(rec.get("event_date") or "")
                if rec_d and year_filter not in rec_d:
                    continue

            ckey = self._build_candidate_key(
                entity_type=entity_type,
                display_name=rec["display_name"],
                serial_no=rec.get("serial_no") or "",
                project_or_site=rec.get("project_or_site") or "",
                company_name=rec.get("company_name") or "",
            )
            dist_ctx = " · ".join(
                p for p in (rec.get("project_or_site"), rec.get("company_name"), rec.get("serial_no")) if p
            )
            self.catalog.upsert_bulk_entity_candidate(
                task_id,
                candidate_key=ckey,
                display_name=rec["display_name"],
                entity_type=entity_type,
                distinguishing_context=dist_ctx,
                status="candidate",
                fields={
                    "serial_no": rec.get("serial_no") or "",
                    "pii_value": rec.get("pii_value") or "",
                    "project": rec.get("project_or_site") or "",
                    "company": rec.get("company_name") or "",
                },
            )
            ev_fp = _fingerprint(
                doc["id"],
                version_id,
                ckey,
                rec["location_label"],
                rec["role_in_doc"],
                rec["fact_type"],
                rec["event_date"],
                rec.get("revision") or "",
            )
            ev_val = str(rec.get("fact_value") or "")
            if rec.get("revision"):
                ev_val = f"[{rec['revision']}] {ev_val}".strip()
            inserted = self.catalog.upsert_bulk_evidence_record(
                task_id,
                evidence_fingerprint=ev_fp,
                candidate_key=ckey,
                doc_id=int(doc["id"]),
                version_id=version_id,
                file_name=doc["file_name"],
                location_label=rec["location_label"],
                page_number=rec.get("page_number"),
                sheet_name=rec.get("sheet_name"),
                row_index=rec.get("row_index"),
                section_title=rec.get("section_title"),
                role_in_doc=rec["role_in_doc"],
                fact_type=rec["fact_type"],
                fact_value=ev_val,
                event_date=rec.get("event_date") or "",
                expiry_date=rec.get("expiry_date") or "",
                project_or_site=rec.get("project_or_site") or "",
                company_name=rec.get("company_name") or "",
                is_signed=rec.get("is_signed"),
                is_template_or_blank=bool(rec.get("is_template_or_blank")),
                excerpt=rec.get("excerpt") or "",
            )
            locations_out.append(rec["location_label"])
            if inserted:
                added += 1
        return added

    # ------------------------------------------------------------------
    # İkinci Geçiş (Hedefli Yeniden Arama) & Yargılama
    # ------------------------------------------------------------------

    def _run_pass2_re_search_if_needed(
        self,
        *,
        task_id: str,
        plan: dict[str, Any],
        cancel_event: Optional[threading.Event] = None,
        timings: Optional[PhaseTimings] = None,
    ) -> int:
        """Eksik alan, adaşlık veya dolaylı kanıt durumunda hedefli ikinci arama yapar; kanıt tamamsa atlar."""
        timings = timings if timings is not None else PhaseTimings()
        candidates = self.catalog.list_bulk_entity_candidates(task_id)
        all_evidence = self.catalog.list_bulk_evidence_records(task_id)
        ev_by_cand: dict[str, list[dict[str, Any]]] = {}
        for ev in all_evidence:
            ev_by_cand.setdefault(ev["candidate_key"], []).append(ev)

        # Adaşlık tespiti (aynı ad-soyad, birden çok candidate_key)
        keys_by_name: dict[str, list[str]] = {}
        for c in candidates:
            nn = normalize_turkish(c["display_name"].lower())
            keys_by_name.setdefault(nn, []).append(c["candidate_key"])

        re_searches = 0
        for cand in candidates:
            if cancel_event and cancel_event.is_set():
                break
            if int(cand.get("pass2_checked") or 0) == 1:
                continue

            ckey = cand["candidate_key"]
            evs = ev_by_cand.get(ckey, [])
            part_evs = [
                e for e in evs
                if not e.get("is_template_or_blank")
                and e.get("role_in_doc") not in {"trainer", "approver", "sample"}
            ]
            has_project = any(str(e.get("project_or_site") or "").strip() for e in part_evs)
            has_date = any(str(e.get("event_date") or "").strip() for e in part_evs)
            is_homonym = len(keys_by_name.get(normalize_turkish(cand["display_name"].lower()), [])) > 1

            # İlk geçişteki kanıt yeterliyse yeniden arama yapma!
            if part_evs and has_project and has_date and not is_homonym:
                self.catalog.upsert_bulk_entity_candidate(
                    task_id,
                    candidate_key=ckey,
                    display_name=cand["display_name"],
                    entity_type=cand["entity_type"],
                    distinguishing_context=cand.get("distinguishing_context") or "",
                    status=cand.get("status") or "candidate",
                    fields=cand.get("fields") or {},
                    pass2_checked=1,
                )
                continue

            # Eksik alan veya adaşlık var -> hedefli FTS5 + hücre araması yap
            re_searches += 1
            tokens = [t for t in cand["display_name"].split() if len(t) >= 2]
            if cand.get("fields", {}).get("serial_no"):
                tokens.append(str(cand["fields"]["serial_no"]))
            with timings.measure("archive_search"):
                fts_hits = self.catalog.search_fts5_doc_ids([cand["display_name"]], limit=50)
                cell_hits = self.catalog.search_cells_doc_ids(tokens, limit=50)
            discovered_ids = set(fts_hits.keys()) | set(cell_hits.keys())

            existing_q = {int(q["doc_id"]): q for q in self.catalog.list_bulk_queue_items(task_id)}
            new_q_items: list[dict[str, Any]] = []
            for did in sorted(discovered_ids):
                if did not in existing_q:
                    doc = self.catalog.get_document_by_id(did)
                    if doc and int(doc.get("is_deleted") or 0) == 0:
                        ver = (
                            self.catalog.get_searchable_document_version(did)
                            if hasattr(self.catalog, "get_searchable_document_version")
                            else self.catalog.get_active_document_version(did)
                        )
                        if ver is None:
                            continue
                        new_q_items.append(
                            {
                                "doc_id": did,
                                "version_id": int(ver["id"]) if ver else None,
                                "sha256": (ver or doc).get("sha256"),
                                "file_name": doc["file_name"],
                                "health_status": doc.get("health_status") or "healthy",
                                "discovery_source": "pass2_targeted",
                                "priority_score": 5.0,
                                "scan_status": "pending",
                            }
                        )
            if new_q_items:
                self.catalog.upsert_bulk_document_queue(task_id, new_q_items)
                for nq in new_q_items:
                    if cancel_event and cancel_event.is_set():
                        break
                    timings.call("document_read", self._process_single_queued_document,
                        task_id=task_id,
                        q_item=nq,
                        plan=plan,
                        cancel_event=cancel_event,
                    )

            self.catalog.upsert_bulk_entity_candidate(
                task_id,
                candidate_key=ckey,
                display_name=cand["display_name"],
                entity_type=cand["entity_type"],
                distinguishing_context=cand.get("distinguishing_context") or "",
                status=cand.get("status") or "candidate",
                fields=cand.get("fields") or {},
                pass2_checked=1,
            )

        return re_searches

    def _materialize_dataset(
        self,
        *,
        task_id: str,
        plan: dict[str, Any],
    ) -> dict[str, Any]:
        """Kalıcı aday & kanıt kayıtlarından sohbet ve Excel için tek doğrulanmış veri kümesi üretir."""
        entity_type = str(plan["entity_type"])
        criterion = str(plan["inclusion_criterion"])
        criterion_label = str(plan["criterion_label"])
        is_isg = bool(plan.get("is_isg_topic"))
        include_pii = bool(plan.get("include_pii"))
        columns = list(plan.get("requested_columns") or _default_columns_for_entity(entity_type, include_pii=include_pii))
        event_columns = _default_event_columns_for_entity(entity_type)

        candidates = self.catalog.list_bulk_entity_candidates(task_id)
        all_evidence = self.catalog.list_bulk_evidence_records(task_id)
        queue_items = self.catalog.list_bulk_queue_items(task_id)

        ev_by_cand: dict[str, list[dict[str, Any]]] = {}
        for ev in all_evidence:
            ev_by_cand.setdefault(ev["candidate_key"], []).append(ev)

        # Adaşlık sayacı (yalnızca geçerli veya aday kayıtlar arasında)
        homonym_counts: dict[str, set[str]] = {}
        for c in candidates:
            nn = normalize_turkish(c["display_name"].lower())
            homonym_counts.setdefault(nn, set()).add(c["candidate_key"])

        verified_rows: list[dict[str, Any]] = []
        event_rows: list[dict[str, Any]] = []
        issues_rows: list[dict[str, Any]] = []
        cited_doc_map: dict[tuple[int, Optional[int]], dict[str, Any]] = {}

        for cand in candidates:
            ckey = cand["candidate_key"]
            evs = ev_by_cand.get(ckey, [])
            if not evs:
                continue

            part_evs = [
                e for e in evs
                if not e.get("is_template_or_blank")
                and e.get("role_in_doc") not in {"trainer", "approver", "sample"}
            ]
            trainer_evs = [e for e in evs if e.get("role_in_doc") == "trainer" and not e.get("is_template_or_blank")]
            approver_evs = [e for e in evs if e.get("role_in_doc") == "approver" and not e.get("is_template_or_blank")]
            template_evs = [e for e in evs if e.get("is_template_or_blank") or e.get("role_in_doc") == "sample"]

            first_ev = (part_evs or trainer_evs or approver_evs or template_evs)[0]
            ctx_label = " · ".join(
                p for p in (first_ev.get("project_or_site"), first_ev.get("company_name")) if p
            )

            # 1) Sadece şablon/boş form/örnek ifade varsa ayır
            if not part_evs and not trainer_evs and not approver_evs:
                issues_rows.append(
                    {
                        "category": "Boş Şablon / Örnek Kayıt",
                        "name": cand["display_name"],
                        "status": "Hariç Tutuldu",
                        "reason": "Boş form veya prosedür içi örnek ifade; gerçek kanıt sayılmaz.",
                        "context": ctx_label,
                        "file_name": first_ev["file_name"],
                        "version_id": first_ev.get("version_id"),
                        "location_label": first_ev["location_label"],
                    }
                )
                self.catalog.upsert_bulk_entity_candidate(
                    task_id,
                    candidate_key=ckey,
                    display_name=cand["display_name"],
                    entity_type=entity_type,
                    distinguishing_context=ctx_label,
                    status="excluded",
                    status_label="Boş Şablon / Örnek",
                    reason="Boş form veya örnek ifade",
                    fields=cand.get("fields") or {},
                    pass2_checked=1,
                )
                continue

            # 2) Kişi listesinde yalnızca eğitmen veya onaylayan olarak geçiyorsa ana listeye karıştırma
            if entity_type == "person" and not part_evs:
                role_lbl = "Eğitmen" if trainer_evs else "Yetkili İmzacı / Onaylayan"
                ref_ev = (trainer_evs or approver_evs)[0]
                issues_rows.append(
                    {
                        "category": f"Rol Ayrımı ({role_lbl})",
                        "name": cand["display_name"],
                        "status": "Kapsam Dışı",
                        "reason": f"Belgede yalnızca '{role_lbl}' rolüyle geçiyor; katılımcı/personel listesine karıştırılmadı.",
                        "context": ctx_label,
                        "file_name": ref_ev["file_name"],
                        "version_id": ref_ev.get("version_id"),
                        "location_label": ref_ev["location_label"],
                    }
                )
                self.catalog.upsert_bulk_entity_candidate(
                    task_id,
                    candidate_key=ckey,
                    display_name=cand["display_name"],
                    entity_type=entity_type,
                    distinguishing_context=ctx_label,
                    status="excluded",
                    status_label=f"Yalnızca {role_lbl}",
                    reason="Katılımcı/personel kanıtı yok",
                    fields=cand.get("fields") or {},
                    pass2_checked=1,
                )
                continue

            # 3) Kişi + İSG ölçüt denetimleri
            if entity_type == "person":
                non_sgk_evs = [e for e in part_evs if e.get("fact_type") != "sgk_entry"]
                sgk_only_evs = [e for e in part_evs if e.get("fact_type") == "sgk_entry"]
                if is_isg and not non_sgk_evs and sgk_only_evs:
                    ref_ev = sgk_only_evs[0]
                    issues_rows.append(
                        {
                            "category": "Yalnız SGK İşe Giriş",
                            "name": cand["display_name"],
                            "status": "Kapsam Dışı / Eksik Kanıt",
                            "reason": "Yalnızca SGK işe giriş belgesi bulundu; İSG kaydı veya İSG eğitim katılımı belgelenmedi.",
                            "context": ctx_label,
                            "file_name": ref_ev["file_name"],
                            "version_id": ref_ev.get("version_id"),
                            "location_label": ref_ev["location_label"],
                        }
                    )
                    self.catalog.upsert_bulk_entity_candidate(
                        task_id,
                        candidate_key=ckey,
                        display_name=cand["display_name"],
                        entity_type=entity_type,
                        distinguishing_context=ctx_label,
                        status="excluded",
                        status_label="Yalnız SGK İşe Giriş",
                        reason="İSG kanıtı yok",
                        fields=cand.get("fields") or {},
                        pass2_checked=1,
                    )
                    continue

                training_evs = [e for e in non_sgk_evs if e.get("fact_type") == "isg_training"]
                roster_evs = [e for e in non_sgk_evs if e.get("fact_type") != "isg_training"]
                signed_training_evs = [
                    e for e in training_evs
                    if e.get("is_signed") is not False
                    and any(
                        tok in normalize_turkish(f"{e.get('fact_value') or ''} {e.get('excerpt') or ''}".lower())
                        for tok in ("tamamla", "katilim", "sertifika", "egitim", "oryantasyon", "imza")
                    )
                ]
                # Açıkça "imzasız" işaretlenmemiş ancak eğitim formunda imza bilgisi varsa True gerekir;
                # "imzasiz" (is_signed is False) olanlar ASLA signed_training_evs içine giremez.
                strictly_signed_training = [e for e in signed_training_evs if e.get("is_signed") is True]
                unsigned_training_evs = [e for e in training_evs if e.get("is_signed") is False]

                if criterion == "training_completed" and not strictly_signed_training:
                    ref_ev = (unsigned_training_evs or non_sgk_evs)[0]
                    why = (
                        "İmzasız eğitim formu; eğitim tamamlanma kanıtı sayılmaz."
                        if unsigned_training_evs
                        else "İmzalı İSG eğitim katılım kanıtı bulunamadı."
                    )
                    issues_rows.append(
                        {
                            "category": "Eğitim Kanıtı Eksik / İmzasız",
                            "name": cand["display_name"],
                            "status": "İmzasız / Doğrulanmadı",
                            "reason": why,
                            "context": ctx_label,
                            "file_name": ref_ev["file_name"],
                            "version_id": ref_ev.get("version_id"),
                            "location_label": ref_ev["location_label"],
                        }
                    )
                    self.catalog.upsert_bulk_entity_candidate(
                        task_id,
                        candidate_key=ckey,
                        display_name=cand["display_name"],
                        entity_type=entity_type,
                        distinguishing_context=ctx_label,
                        status="excluded",
                        status_label="İmzasız / Doğrulanmadı",
                        reason=why,
                        fields=cand.get("fields") or {},
                        pass2_checked=1,
                    )
                    continue

                if unsigned_training_evs and not strictly_signed_training and not roster_evs:
                    # Tümü yalnızca imzasız eğitim formu olan kişi -> Eksikler'e ayır, asla "Eğitim Tamamlandı" yapma!
                    ref_ev = unsigned_training_evs[0]
                    issues_rows.append(
                        {
                            "category": "İmzasız Eğitim Formu",
                            "name": cand["display_name"],
                            "status": "İmzasız / Doğrulanmadı",
                            "reason": "Yalnızca imzasız eğitim formu bulundu; eğitim tamamlanması doğrulanamadı.",
                            "context": ctx_label,
                            "file_name": ref_ev["file_name"],
                            "version_id": ref_ev.get("version_id"),
                            "location_label": ref_ev["location_label"],
                        }
                    )
                    self.catalog.upsert_bulk_entity_candidate(
                        task_id,
                        candidate_key=ckey,
                        display_name=cand["display_name"],
                        entity_type=entity_type,
                        distinguishing_context=ctx_label,
                        status="excluded",
                        status_label="İmzasız / Doğrulanmadı",
                        reason="İmzasız eğitim formu",
                        fields=cand.get("fields") or {},
                        pass2_checked=1,
                    )
                    continue

                # Doğrulanmış kişi satırı oluştur
                valid_events = list(non_sgk_evs)
                # Tarih/revizyona göre sırala (en yeni en başta)
                valid_events.sort(
                    key=lambda e: (
                        _normalize_date_sort_key(e.get("event_date") or ""),
                        _parse_revision_rank(e.get("fact_value") or ""),
                        int(e.get("doc_id") or 0),
                    ),
                    reverse=True,
                )
                latest_ev = valid_events[0]

                # Farklı tarihli statüleri asla tek bir "Aktif" değerine dönüştürme!
                if strictly_signed_training and not unsigned_training_evs:
                    status_val = "İSG Eğitimi Tamamlandı (İmzalı)"
                    record_type_lbl = "İmzalı İSG Eğitim Katılımı"
                elif strictly_signed_training and unsigned_training_evs:
                    status_val = "Kayıt Doğrulandı (Karma İmzalı/İmzasız — Olaylara Bakınız)"
                    record_type_lbl = "İSG Kayıt + Eğitim"
                elif roster_evs:
                    status_val = "İSG Kaydı Doğrulandı"
                    record_type_lbl = "İSG Personel Kaydı"
                else:
                    status_val = "Kayıt Doğrulandı"
                    record_type_lbl = "İSG Eğitim Katılım Kaydı"

                is_homonym = len(homonym_counts.get(normalize_turkish(cand["display_name"].lower()), set())) > 1
                note_parts: list[str] = []
                if is_homonym:
                    note_parts.append(f"Adaş kayıt ayrımı: {ctx_label or latest_ev['file_name']}")
                if len(valid_events) > 1:
                    note_parts.append(f"{len(valid_events)} ayrı olay/kayıt Olaylar sayfasında")

                proj_disp = latest_ev.get("project_or_site") or "Kayıtta belirtilmemiş"
                comp_disp = latest_ev.get("company_name") or "Kayıtta belirtilmemiş"
                date_disp = latest_ev.get("event_date") or "Kayıtta belirtilmemiş"
                row_vals = {
                    "row_kind": "Kişi (Benzersiz)",
                    "display_name": cand["display_name"],
                    "record_type": record_type_lbl,
                    "project": proj_disp,
                    "company": comp_disp,
                    "status": status_val,
                    "event_date": date_disp,
                    "event_count": len(valid_events),
                    "distinguishing_context": " · ".join(note_parts) if note_parts else (ctx_label or "—"),
                    "source_doc": latest_ev["file_name"],
                    "source_version": latest_ev["version_id"] if latest_ev.get("version_id") is not None else "—",
                    "source_location": latest_ev["location_label"],
                }
                if include_pii:
                    row_vals["tc_masked"] = cand.get("fields", {}).get("pii_value") or "Kayıtta belirtilmemiş"

                verified_rows.append(
                    {
                        "candidate_key": ckey,
                        "display_name": cand["display_name"],
                        "status_value": status_val,
                        "values": row_vals,
                        "evidence": valid_events,
                    }
                )

                for ev in valid_events:
                    ev_norm = normalize_turkish(f"{ev.get('fact_value') or ''} {ev.get('excerpt') or ''}".lower())
                    if ev.get("is_signed") is True:
                        sig_lbl = "İmzalı"
                    elif ev.get("is_signed") is False:
                        sig_lbl = "İmzasız"
                    else:
                        sig_lbl = "Belirtilmemiş"
                    if ev.get("fact_type") == "isg_training":
                        ev_status = "İSG Eğitimi Tamamlandı (İmzalı)" if ev.get("is_signed") is True else (
                            "İmzasız Form (Tamamlanmadı)" if ev.get("is_signed") is False else "Eğitim Kaydı Doğrulandı"
                        )
                    elif "aktif" in ev_norm:
                        ev_status = "Aktif (Belgede Beyan Edildi)"
                    else:
                        ev_status = "İSG Kaydı Doğrulandı"
                    event_rows.append(
                        {
                            "candidate_key": ckey,
                            "values": {
                                "row_kind": "Olay",
                                "display_name": cand["display_name"],
                                "project": ev.get("project_or_site") or "Kayıtta belirtilmemiş",
                                "company": ev.get("company_name") or "Kayıtta belirtilmemiş",
                                "fact_type": "İSG Eğitimi" if ev.get("fact_type") == "isg_training" else "İSG Personel Kaydı",
                                "event_date": ev.get("event_date") or "Kayıtta belirtilmemiş",
                                "signature_status": sig_lbl,
                                "status": ev_status,
                                "source_doc": ev["file_name"],
                                "source_version": ev["version_id"] if ev.get("version_id") is not None else "—",
                                "source_location": ev["location_label"],
                            },
                        }
                    )
                    cited_doc_map[(int(ev["doc_id"]), ev.get("version_id"))] = {
                        "doc_id": int(ev["doc_id"]),
                        "version_id": ev.get("version_id"),
                        "file_name": ev["file_name"],
                        "page_number": ev.get("page_number"),
                        "sheet_name": ev.get("sheet_name"),
                        "row_index": ev.get("row_index"),
                        "section_title": ev.get("section_title"),
                        "snippet": ev.get("excerpt") or "",
                    }

                self.catalog.upsert_bulk_entity_candidate(
                    task_id,
                    candidate_key=ckey,
                    display_name=cand["display_name"],
                    entity_type=entity_type,
                    distinguishing_context=ctx_label,
                    status="verified",
                    status_label=status_val,
                    reason="Kanıt doğrulandı",
                    fields=cand.get("fields") or {},
                    pass2_checked=1,
                )

            # 4) Kalibrasyon / Genel Kayıtlar (domain-generic!)
            else:
                part_evs.sort(
                    key=lambda e: (
                        _parse_revision_rank(e.get("fact_value") or ""),
                        _normalize_date_sort_key(e.get("event_date") or ""),
                        int(e.get("doc_id") or 0),
                    ),
                    reverse=True,
                )
                latest_ev = part_evs[0]
                rev_m = _REV_PAT_RE.search(str(latest_ev.get("fact_value") or ""))
                rev_lbl = rev_m.group(0).strip() if rev_m else "—"
                ev_blob = normalize_turkish(f"{latest_ev.get('fact_value') or ''} {latest_ev.get('excerpt') or ''}".lower())
                if any(k in ev_blob for k in ("suresi dolmus", "gecersiz", "uygunsuz", "iptal", "red")):
                    status_val = "Süresi Dolmuş / Uygunsuz"
                elif any(k in ev_blob for k in ("gecerli", "uygun", "kalibre", "pass")):
                    status_val = "Kalibre Edildi (Geçerli)" if entity_type == "calibration" else "Geçerli"
                else:
                    status_val = "Kayıt Doğrulandı"

                serial_no = str(cand.get("fields", {}).get("serial_no") or "").strip() or "Kayıtta belirtilmemiş"
                proj_disp = latest_ev.get("project_or_site") or "Kayıtta belirtilmemiş"
                comp_disp = latest_ev.get("company_name") or "Kayıtta belirtilmemiş"
                date_disp = latest_ev.get("event_date") or "Kayıtta belirtilmemiş"
                exp_disp = latest_ev.get("expiry_date") or "Kayıtta belirtilmemiş"

                if entity_type == "calibration":
                    row_vals = {
                        "row_kind": "Cihaz (Benzersiz)",
                        "device_name": cand["display_name"],
                        "serial_no": serial_no,
                        "project": proj_disp,
                        "company": comp_disp,
                        "status": status_val,
                        "calibration_date": date_disp,
                        "expiry_date": exp_disp,
                        "revision": rev_lbl,
                        "source_doc": latest_ev["file_name"],
                        "source_version": latest_ev["version_id"] if latest_ev.get("version_id") is not None else "—",
                        "source_location": latest_ev["location_label"],
                    }
                else:
                    row_vals = {
                        "row_kind": "Kayıt (Benzersiz)",
                        "display_name": cand["display_name"],
                        "record_type": latest_ev.get("fact_type") or "Arşiv Kaydı",
                        "project": proj_disp,
                        "company": comp_disp,
                        "status": status_val,
                        "event_date": date_disp,
                        "revision": rev_lbl,
                        "source_doc": latest_ev["file_name"],
                        "source_version": latest_ev["version_id"] if latest_ev.get("version_id") is not None else "—",
                        "source_location": latest_ev["location_label"],
                    }

                verified_rows.append(
                    {
                        "candidate_key": ckey,
                        "display_name": cand["display_name"],
                        "status_value": status_val,
                        "values": row_vals,
                        "evidence": part_evs,
                    }
                )

                for ev in part_evs:
                    ev_rev_m = _REV_PAT_RE.search(str(ev.get("fact_value") or ""))
                    ev_rev = ev_rev_m.group(0).strip() if ev_rev_m else "—"
                    if entity_type == "calibration":
                        event_rows.append(
                            {
                                "candidate_key": ckey,
                                "values": {
                                    "row_kind": "Olay / Revizyon",
                                    "device_name": cand["display_name"],
                                    "serial_no": serial_no,
                                    "project": ev.get("project_or_site") or "Kayıtta belirtilmemiş",
                                    "event_date": ev.get("event_date") or "Kayıtta belirtilmemiş",
                                    "expiry_date": ev.get("expiry_date") or "Kayıtta belirtilmemiş",
                                    "revision": ev_rev,
                                    "status": status_val,
                                    "source_doc": ev["file_name"],
                                    "source_version": ev["version_id"] if ev.get("version_id") is not None else "—",
                                    "source_location": ev["location_label"],
                                },
                            }
                        )
                    cited_doc_map[(int(ev["doc_id"]), ev.get("version_id"))] = {
                        "doc_id": int(ev["doc_id"]),
                        "version_id": ev.get("version_id"),
                        "file_name": ev["file_name"],
                        "page_number": ev.get("page_number"),
                        "sheet_name": ev.get("sheet_name"),
                        "row_index": ev.get("row_index"),
                        "section_title": ev.get("section_title"),
                        "snippet": ev.get("excerpt") or "",
                    }

                self.catalog.upsert_bulk_entity_candidate(
                    task_id,
                    candidate_key=ckey,
                    display_name=cand["display_name"],
                    entity_type=entity_type,
                    distinguishing_context=ctx_label,
                    status="verified",
                    status_label=status_val,
                    reason="Kanıt doğrulandı",
                    fields=cand.get("fields") or {},
                    pass2_checked=1,
                )

        # Kaynaklar & okunamayan belgeler
        sources_sheet_rows: list[dict[str, Any]] = []
        scanned_docs_count = 0
        unreadable_docs_count = 0
        for q in queue_items:
            st = str(q.get("scan_status") or "")
            if st == "done":
                scanned_docs_count += 1
            elif st in {"unreadable", "error"}:
                unreadable_docs_count += 1
                issues_rows.append(
                    {
                        "category": "Okunamayan / İndekslenmemiş Belge",
                        "name": q["file_name"],
                        "status": "Doğrulanamadı",
                        "reason": q.get("error_reason") or "Belge okunamadı veya metin indeksi yok.",
                        "context": "Arşiv Tarama Kapsamı",
                        "file_name": q["file_name"],
                        "version_id": q.get("version_id"),
                        "location_label": "Belge Bütünü",
                    }
                )
            sources_sheet_rows.append(
                {
                    "doc_id": q["doc_id"],
                    "file_name": q["file_name"],
                    "version_id": q.get("version_id"),
                    "sha256": q.get("sha256"),
                    "health_status": q.get("health_status"),
                    "scan_status": st,
                    "extracted_count": int(q.get("extracted_count") or 0),
                    "locations_summary": q.get("locations_summary") or "",
                    "reason": q.get("error_reason") or "",
                }
            )

        plan_row = self.catalog.get_bulk_research_plan(task_id) or {}
        total_accessible = int(plan_row.get("total_accessible_docs") or self.catalog.count_accessible_documents())
        cand_total = len(queue_items)
        re_search_cnt = int(plan_row.get("re_search_count") or 0)
        inspected_records = len(all_evidence)
        d_ver = int(plan_row.get("dataset_version") or 0) + 1

        filters_obj = dict(plan.get("filters") or {})
        filters_lbl = (
            ", ".join(f"{k}: {v}" for k, v in filters_obj.items() if v)
            if filters_obj
            else "Filtre yok (tüm erişilebilir arşiv)"
        )
        cov_lbl = (
            f"Kısmi / okunamayan belgeler var ({scanned_docs_count}/{cand_total} aday okundu, {unreadable_docs_count} okunamayan)"
            if unreadable_docs_count > 0 or scanned_docs_count < cand_total
            else f"Tam aday taraması ({scanned_docs_count}/{cand_total} aday belge, {total_accessible} toplam erişilebilir belge içinde)"
        )

        dataset: dict[str, Any] = {
            "columns": columns,
            "event_columns": event_columns,
            "verified_rows": verified_rows,
            "event_rows": event_rows,
            "sources": sources_sheet_rows,
            "issues": issues_rows,
            "citations": list(cited_doc_map.values()),
            "summary": {
                "title": "Kanıtlı Arşiv Toplu Liste Raporu",
                "task_id": task_id,
                "generated_at": _utc_now(),
                "entity_type": entity_type,
                "entity_type_label": plan.get("entity_type_label") or entity_type,
                "inclusion_criterion": criterion,
                "inclusion_criterion_label": criterion_label,
                "filters": filters_obj,
                "filters_label": filters_lbl,
                "coverage_label": cov_lbl,
                "total_accessible_docs": total_accessible,
                "candidate_docs_total": cand_total,
                "scanned_docs": scanned_docs_count,
                "inspected_records": inspected_records,
                "verified_entity_count": len(verified_rows),
                "verified_event_count": len(event_rows),
                "issue_record_count": len([i for i in issues_rows if i.get("category") != "Okunamayan / İndekslenmemiş Belge"]),
                "unreadable_doc_count": unreadable_docs_count,
                "re_search_count": re_search_cnt,
                "dataset_version": f"v{d_ver}",
            },
        }
        return dataset

    # ------------------------------------------------------------------
    # Doğrulanmış Excel Üretimi, Hücre Kontrolü ve Hata Kurtarma
    # ------------------------------------------------------------------

    def _export_persisted_dataset(
        self,
        *,
        task_id: str,
        dataset: dict[str, Any],
        save_to_desktop: bool = False,
        fail_excel_step: bool = False,
    ) -> dict[str, Any]:
        """Kalıcı veri kümesinden geçici konuma .xlsx yazar, gerçek hücreleri doğrular ve atomik yayımlar."""
        summary = dict(dataset.get("summary") or {})
        entity_type = str(summary.get("entity_type") or "record")
        base_slug = {
            "person": "isg_kanitli_kisi_listesi",
            "calibration": "kalibrasyon_belgeleri_listesi",
        }.get(entity_type, "arsiv_toplu_liste")
        slug = sanitize_pdf_filename(base_slug, default="arsiv_toplu_liste")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        desired_name = f"{slug}_{stamp}_{task_id[-8:]}.xlsx"

        staging_dir = (self.work_root / task_id).resolve()
        staging_dir.mkdir(parents=True, exist_ok=True)
        staging_path = staging_dir / f"staging_{uuid.uuid4().hex[:8]}.xlsx"

        self.task_registry.start_step(task_id, "produce", input_data={"tool_name": "bulk_excel_writer"})
        try:
            if fail_excel_step:
                raise RuntimeError("Simüle edilen Excel yazım/doğrulama hatası (test enjeksiyonu).")

            build_verified_bulk_excel(staging_path, dataset=dataset)
            verification = verify_bulk_excel_file(staging_path, dataset=dataset)
            if not verification.get("valid"):
                errs = "; ".join(verification.get("errors") or ["Excel hücre doğrulaması başarısız."])
                raise ValueError(errs)

            self.export_dir.mkdir(parents=True, exist_ok=True)
            delivered_path, d_meta = atomic_deliver_file(
                staging_path,
                self.export_dir,
                desired_name,
                expected_sha256=verification.get("sha256"),
            )
            desktop_path_str: Optional[str] = None
            if save_to_desktop:
                desk_target, _ = atomic_deliver_file(
                    delivered_path,
                    self.desktop_dir,
                    f"{slug}.xlsx",
                    expected_sha256=d_meta["sha256"],
                )
                desktop_path_str = str(desk_target)

            export_info = {
                "export_id": delivered_path.name,
                "file_name": delivered_path.name,
                "file_path": str(delivered_path),
                "download_url": f"/api/export/file/{delivered_path.name}",
                "desktop_path": desktop_path_str,
                "size_bytes": d_meta["size_bytes"],
                "sha256": d_meta["sha256"],
                "file_type": "xlsx",
                "sheets": verification.get("sheets") or [],
                "checked_rows": verification.get("checked_rows") or 0,
                "checked_events": verification.get("checked_events") or 0,
                "validation": {
                    "valid": True,
                    "checked_rows": verification.get("checked_rows") or 0,
                    "checked_events": verification.get("checked_events") or 0,
                    "sheets": verification.get("sheets") or [],
                    "sha256": d_meta["sha256"],
                    "size_bytes": d_meta["size_bytes"],
                },
            }
            self.task_registry.complete_step(
                task_id,
                "produce",
                output_data={"file_exports": [export_info], "verified": True},
            )
            return export_info
        except Exception as exc:
            self.task_registry.fail_step(task_id, "produce", str(exc))
            raise
        finally:
            try:
                staging_path.unlink(missing_ok=True)
            except OSError:
                pass

    def export_from_persisted_task(
        self,
        task_id: str,
        *,
        save_to_desktop: bool = False,
        fail_excel_step: bool = False,
    ) -> dict[str, Any]:
        """Kaynak taramayı tekrarlamadan kalıcı veri kümesinden doğrulanmış Excel'i (yeniden) üretir."""
        plan = self.catalog.get_bulk_research_plan(task_id)
        if not plan:
            raise LookupError(f"Toplu araştırma görevi bulunamadı: {task_id}")
        dataset = plan.get("dataset")
        if not isinstance(dataset, dict):
            dataset = self._materialize_dataset(task_id=task_id, plan=plan)
            self.catalog.update_bulk_research_plan(
                task_id,
                dataset=dataset,
                dataset_version=int(plan.get("dataset_version") or 0) + 1,
            )
        export_info = self._export_persisted_dataset(
            task_id=task_id,
            dataset=dataset,
            save_to_desktop=save_to_desktop,
            fail_excel_step=fail_excel_step,
        )
        self.catalog.update_bulk_research_plan(
            task_id,
            status="completed",
            phase="done",
            output_file=export_info,
            error_message=None,
            finished_at=_utc_now(),
        )
        self.catalog.cleanup_bulk_temporary_queues(task_id)
        return export_info

    # ------------------------------------------------------------------
    # Sohbet Özeti & Nihai Payload Üretici (Sadece Kalıcı Veri Kümesinden!)
    # ------------------------------------------------------------------

    @staticmethod
    def build_summary_markdown(dataset: dict[str, Any], *, export_info: Optional[dict[str, Any]], export_error: Optional[str] = None) -> str:
        s = dict(dataset.get("summary") or {})
        verified_cnt = int(s.get("verified_entity_count") or 0)
        event_cnt = int(s.get("verified_event_count") or 0)
        scanned_docs = int(s.get("scanned_docs") or 0)
        cand_docs = int(s.get("candidate_docs_total") or 0)
        total_acc = int(s.get("total_accessible_docs") or 0)
        inspected = int(s.get("inspected_records") or 0)
        issue_cnt = int(s.get("issue_record_count") or 0)
        unreadable_cnt = int(s.get("unreadable_doc_count") or 0)
        re_search_cnt = int(s.get("re_search_count") or 0)
        entity_noun = "kişi" if s.get("entity_type") == "person" else ("cihaz/kalibrasyon" if s.get("entity_type") == "calibration" else "kayıt")

        lead = (
            f"{scanned_docs} belgede {inspected} kayıt incelendi. "
            f"{verified_cnt} benzersiz {entity_noun} doğrulandı ({event_cnt} olay/kayıt). "
            f"{issue_cnt} belirsiz/kapsam dışı kayıt ve {unreadable_cnt} okunamayan belge var."
        )
        lines = [
            "### Kanıtlı Toplu Arşiv Araştırması Özeti",
            "",
            lead,
            "",
            f"- **Kullanılan Ölçüt:** {s.get('inclusion_criterion_label') or '—'}",
            f"- **Uygulanan Filtreler:** {s.get('filters_label') or 'Filtre yok'}",
            f"- **Belge Kapsamı:** {scanned_docs}/{cand_docs} aday belge tarandı (erişilebilir katalog toplamı: {total_acc} belge; 2. geçiş hedefli arama: {re_search_cnt})",
        ]
        if unreadable_cnt > 0:
            lines.append(
                f"- **Kapsam Notu:** {unreadable_cnt} belge okunamadığı veya henüz indekslenmediği için sonuç tam kapsam iddiası taşımaz; ayrıntılar `Eksikler` sayfasındadır."
            )
        if verified_cnt == 0:
            lines.append("- **Sonuç:** Ölçüte uygun doğrulanmış kayıt bulunamadı (örnek veya uydurma satır eklenmedi).")
        if export_info and export_info.get("download_url"):
            lines.extend(
                [
                    "",
                    f"**Excel Hazır:** `{export_info['file_name']}` ({export_info.get('checked_rows', verified_cnt)} ana satır ve gerçek hücreler doğrulandı). Excel’i indir.",
                ]
            )
        elif export_error:
            lines.extend(
                [
                    "",
                    f"**Uyarı — Araştırma hazır, Excel üretilemedi:** {export_error}",
                    "Tarama ve doğrulama sonuçları korundu; yeniden tarama yapmadan Excel üretimini tekrar deneyebilirsiniz.",
                ]
            )
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Ana Akış: Başlatma, Soru Kartı, Kesme & Kaldığı Yerden Devam
    # ------------------------------------------------------------------

    def stream_execute(
        self,
        *,
        question: str,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
        save_to_desktop: bool = False,
        cancel_event: Optional[threading.Event] = None,
        explicit_criterion: Optional[str] = None,
        allow_clarification_card: bool = True,
        pause_after_docs: Optional[int] = None,
        fail_excel_step: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Toplu araştırmayı başlatır; kapsam belirsizse tek soru kartı açar, aksi halde iki geçiş + Excel yürütür."""
        started_t = time.perf_counter()
        timings = PhaseTimings()
        plan = classify_bulk_research_plan(question, explicit_criterion=explicit_criterion)
        active_task_id = task_id or self.task_registry.create_task(
            "bulk_research",
            question,
            session_id=session_id,
            steps=("search", "read", "calculate", "produce", "validate", "publish"),
            model_name="bulk_research_pipeline",
        )
        eff_cancel = cancel_event or self.task_registry.get_cancel_event(active_task_id)
        total_accessible = self.catalog.count_accessible_documents()

        # Başlangıçta soru kartı gerekiyorsa (tek netleştirme kartı!)
        if allow_clarification_card and plan.get("needs_clarification") and self.official_doc_service is not None:
            doc_id = f"bulk_{uuid.uuid4().hex[:10]}"
            q_id = f"q_{uuid.uuid4().hex[:10]}"
            self.catalog.create_official_document_draft(
                document_id=doc_id,
                task_id=active_task_id,
                session_id=session_id,
                document_type="bulk_research",
                user_request=question,
                status="collecting",
                fields={
                    "topic_title": "İSG Kayıtlı Kişi Listesi Kapsamı",
                    "bulk_task_id": active_task_id,
                    "save_to_desktop": bool(save_to_desktop),
                },
                provenance={},
                options_context={"bulk_task_id": active_task_id},
                citations=[],
            )
            options = [
                {
                    "option_id": "scope:all_isg_records",
                    "label": "Tüm İSG personel kayıtları (katılımcı / personel olarak geçenler)",
                    "action": "select",
                },
                {
                    "option_id": "scope:training_completed",
                    "label": "Yalnız eğitim katılımı belgelenenler (imzalı İSG eğitim formu)",
                    "action": "select",
                },
            ]
            q_row = self.catalog.create_official_document_question(
                question_id=q_id,
                document_id=doc_id,
                task_id=active_task_id,
                session_id=session_id,
                field_id="bulk_scope",
                prompt_text=(
                    "İSG kayıtları için farklı ölçütler listeye girecek kişileri değiştirebilir. "
                    "Bu araştırmada hangi kapsamı esas alalım?"
                ),
                field_label="Kapsam Ölçütü Seçimi",
                options=options,
                allow_free_text=True,
                free_text_placeholder="Kendi ölçütümü yazacağım (örn. yalnızca 2025 eğitimleri)…",
                is_sensitive=False,
            )
            self.catalog.create_bulk_research_plan(
                task_id=active_task_id,
                session_id=session_id,
                user_request=question,
                entity_type=plan["entity_type"],
                inclusion_criterion=plan["inclusion_criterion"],
                criterion_label=plan["criterion_label"],
                filters=plan["filters"],
                requested_columns=plan["requested_columns"],
                output_type=plan["output_type"],
                status="needs_clarification",
                phase="clarify",
                total_accessible_docs=total_accessible,
                clarification_question_id=q_id,
                clarification_document_id=doc_id,
            )
            draft = self.catalog.get_official_document_draft(doc_id) or {}
            card = self.official_doc_service._question_row_to_card_payload(q_row, draft)
            self.task_registry.finish_task(
                active_task_id,
                status="partial",
                payload={"status": "needs_clarification", "bulk_task_id": active_task_id, "document_id": doc_id},
                model_name="bulk_research_pipeline",
            )
            ans_txt = (
                "Toplu İSG arşiv araştırmasına başlamadan önce kapsam ölçütünü netleştirelim. "
                "Lütfen aşağıdaki karttan seçiminizi yapın; ardından arşiv taranıp Excel dosyası otomatik hazırlanacaktır."
            )
            payload = finalize_contract_fields(
                mode="assistant",
                knowledge_type="archive",
                answer_text=ans_txt,
                citations=[],
                catalog=self.catalog,
                warnings=["Kapsam ölçütü seçimi bekleniyor."],
                file_exports=[],
                abstained=False,
                verified=True,
                extra_coverage={
                    "task_id": active_task_id,
                    "bulk_task_id": active_task_id,
                    "document_id": doc_id,
                    "mode": "bulk_research:clarification",
                },
            )
            payload.update(
                {
                    "task_id": active_task_id,
                    "question": question,
                    "answer_text": ans_txt,
                    "provider_used": "bulk_research_pipeline",
                    "status": "needs_clarification",
                    "interactive_cards": [card],
                    "pdf_export": None,
                }
            )
            yield {"type": "sources", "sources": []}
            yield {"type": "token", "delta": ans_txt}
            yield {"type": "done", "payload": payload}
            return

        # Planı kaydet ve aday belgeleri keşfet
        self.catalog.create_bulk_research_plan(
            task_id=active_task_id,
            session_id=session_id,
            user_request=question,
            entity_type=plan["entity_type"],
            inclusion_criterion=plan["inclusion_criterion"],
            criterion_label=plan["criterion_label"],
            filters=plan["filters"],
            requested_columns=plan["requested_columns"],
            output_type=plan["output_type"],
            status="running",
            phase="pass1",
            total_accessible_docs=total_accessible,
        )
        yield {
            "type": "status",
            "stage": "search",
            "task_id": active_task_id,
            "phase_timings_ms": timings.snapshot(),
            "message": f"Kapsamdaki belgeler belirleniyor (toplam erişilebilir: {total_accessible} belge)…",
        }
        self.task_registry.start_step(active_task_id, "search")
        cand_docs = timings.call("archive_search", self._discover_candidate_documents, plan=plan)
        self.catalog.upsert_bulk_document_queue(active_task_id, cand_docs)
        self.catalog.update_bulk_research_plan(
            active_task_id,
            candidate_docs_total=len(cand_docs),
        )
        self.task_registry.complete_step(
            active_task_id,
            "search",
            output_data={"candidate_docs_total": len(cand_docs), "total_accessible_docs": total_accessible},
        )

        yield from self._execute_scan_and_export_loop(
            task_id=active_task_id,
            question=question,
            started_t=started_t,
            save_to_desktop=save_to_desktop,
            cancel_event=eff_cancel,
            pause_after_docs=pause_after_docs,
            fail_excel_step=fail_excel_step,
            timings=timings,
        )

    def stream_resume(
        self,
        task_id: str,
        *,
        save_to_desktop: bool = False,
        cancel_event: Optional[threading.Event] = None,
        pause_after_docs: Optional[int] = None,
        fail_excel_step: bool = False,
        explicit_criterion: Optional[str] = None,
    ) -> Iterator[dict[str, Any]]:
        """Kesilmiş veya Excel aşamasında kalmış toplu araştırmayı tekrarlama yapmadan sürdürür."""
        started_t = time.perf_counter()
        timings = PhaseTimings()
        plan_row = self.catalog.get_bulk_research_plan(task_id)
        if not plan_row:
            raise LookupError(f"Toplu araştırma görevi bulunamadı: {task_id}")

        # Çift "Devam et" tıklaması veya zaten tamamlanmış görevde idempotent dönüş
        if plan_row.get("status") == "completed" and plan_row.get("phase") == "done" and isinstance(plan_row.get("output_file"), dict):
            exp = plan_row["output_file"]
            fp = Path(str(exp.get("file_path") or ""))
            if fp.exists() and fp.stat().st_size > 0 and isinstance(plan_row.get("dataset"), dict):
                ds = plan_row["dataset"]
                ans_txt = self.build_summary_markdown(ds, export_info=exp)
                cits = enrich_citations(ds.get("citations") or [], self.catalog)
                payload = finalize_contract_fields(
                    mode="assistant",
                    knowledge_type="archive",
                    answer_text=ans_txt,
                    citations=cits,
                    catalog=self.catalog,
                    file_exports=[exp],
                    abstained=False,
                    verified=True,
                    extra_coverage={"task_id": task_id, "bulk_task_id": task_id, "idempotent_replay": True},
                )
                payload.update(
                    {
                        "task_id": task_id,
                        "question": plan_row["user_request"],
                        "answer_text": ans_txt,
                        "provider_used": "bulk_research_pipeline",
                        "pdf_export": None,
                        "idempotent_replay": True,
                    }
                )
                yield {"type": "sources", "sources": cits}
                yield {"type": "token", "delta": ans_txt}
                yield {"type": "done", "payload": payload}
                return

        if explicit_criterion:
            updated_plan = classify_bulk_research_plan(plan_row["user_request"], explicit_criterion=explicit_criterion)
            self.catalog.update_bulk_research_plan(
                task_id,
                inclusion_criterion=updated_plan["inclusion_criterion"],
                criterion_label=updated_plan["criterion_label"],
                status="running",
                phase="pass1",
            )
            plan_row = self.catalog.get_bulk_research_plan(task_id) or plan_row

        # Eğer henüz belge kuyruğu hiç oluşturulmadıysa (ör. soru kartı yeni cevaplandı) keşfi yap
        existing_q = self.catalog.list_bulk_queue_items(task_id)
        if not existing_q and plan_row.get("phase") in {"plan", "clarify", "pass1"}:
            plan_cfg = classify_bulk_research_plan(
                plan_row["user_request"],
                explicit_criterion=plan_row.get("inclusion_criterion"),
            )
            self.catalog.update_bulk_research_plan(task_id, status="running", phase="pass1")
            self.task_registry.start_step(task_id, "search")
            yield {"type": "status", "stage": "search", "task_id": task_id, "phase_timings_ms": timings.snapshot(),
                   "message": "Arşivdeki aday belgeler belirleniyor…"}
            cand_docs = timings.call("archive_search", self._discover_candidate_documents, plan=plan_cfg)
            self.catalog.upsert_bulk_document_queue(task_id, cand_docs)
            self.catalog.update_bulk_research_plan(task_id, candidate_docs_total=len(cand_docs))
            self.task_registry.complete_step(task_id, "search", output_data={"candidate_docs_total": len(cand_docs)})

        # TaskRegistry devam kaydı
        try:
            self.task_registry.prepare_resume(task_id)
        except Exception:
            pass
        self.task_registry.clear_cancel_event(task_id)
        eff_cancel = cancel_event or self.task_registry.get_cancel_event(task_id)

        # Yalnız Excel aşaması başarısız olmuşsa -> kaynak taramasını ASLA tekrarlama!
        if plan_row.get("phase") == "export_failed" and isinstance(plan_row.get("dataset"), dict):
            yield {
                "type": "status",
                "stage": "produce",
                "phase_timings_ms": timings.snapshot(),
                "task_id": task_id,
                "message": "Kaynak taraması korundu; kalıcı veri kümesinden Excel yeniden üretiliyor…",
            }
            yield from self._export_and_finish(
                task_id=task_id,
                question=plan_row["user_request"],
                dataset=plan_row["dataset"],
                started_t=started_t,
                save_to_desktop=save_to_desktop,
                fail_excel_step=fail_excel_step,
                timings=timings,
            )
            return

        self.catalog.update_bulk_research_plan(task_id, status="running")
        yield from self._execute_scan_and_export_loop(
            task_id=task_id,
            question=plan_row["user_request"],
            started_t=started_t,
            save_to_desktop=save_to_desktop,
            cancel_event=eff_cancel,
            pause_after_docs=pause_after_docs,
            fail_excel_step=fail_excel_step,
            timings=timings,
        )

    def _execute_scan_and_export_loop(
        self,
        *,
        task_id: str,
        question: str,
        started_t: float,
        save_to_desktop: bool,
        cancel_event: threading.Event,
        pause_after_docs: Optional[int],
        fail_excel_step: bool,
        timings: PhaseTimings,
    ) -> Iterator[dict[str, Any]]:
        plan_row = self.catalog.get_bulk_research_plan(task_id) or {}
        plan_cfg = classify_bulk_research_plan(
            question,
            explicit_criterion=plan_row.get("inclusion_criterion"),
        )
        plan_cfg["filters"] = dict(plan_row.get("filters") or plan_cfg.get("filters") or {})
        plan_cfg["requested_columns"] = list(plan_row.get("requested_columns") or plan_cfg.get("requested_columns") or [])

        queue_all = self.catalog.list_bulk_queue_items(task_id)
        cand_total = len(queue_all)
        done_so_far = sum(1 for q in queue_all if q["scan_status"] in {"done", "unreadable", "skipped"})
        pending_items = [q for q in queue_all if q["scan_status"] in {"pending", "processing"}]

        self.task_registry.start_step(task_id, "read", input_data={"pending_docs": len(pending_items), "total_docs": cand_total})
        processed_this_run = 0
        interrupted = False

        if pending_items:
            yield {"type": "status", "stage": "read", "task_id": task_id, "message": "Aday belgeler okunuyor…",
                   "progress": {"candidate_docs_total": cand_total, "scanned_docs": done_so_far},
                   "phase_timings_ms": timings.snapshot()}

        for q_it in pending_items:
            if cancel_event.is_set() or self.task_registry.is_cancelled(task_id):
                interrupted = True
                break
            res = timings.call("document_read", self._process_single_queued_document,
                task_id=task_id,
                q_item=q_it,
                plan=plan_cfg,
                cancel_event=cancel_event,
            )
            if res.get("status") == "interrupted":
                interrupted = True
                break
            processed_this_run += 1
            done_so_far += 1
            cand_count_now = len(self.catalog.list_bulk_entity_candidates(task_id))
            if processed_this_run % 5 == 0 or done_so_far == cand_total:
                progress_obj = {
                    "phase": "pass1",
                    "scanned_docs": done_so_far,
                    "candidate_docs_total": cand_total,
                    "candidate_entities": cand_count_now,
                }
                self.catalog.update_bulk_research_plan(
                    task_id,
                    scanned_docs_count=done_so_far,
                    inspected_records_count=len(self.catalog.list_bulk_evidence_records(task_id)),
                )
                yield {
                    "type": "status",
                    "stage": "read",
                    "task_id": task_id,
                    "progress": progress_obj,
                    "phase_timings_ms": timings.snapshot(),
                    "message": f"{done_so_far}/{cand_total} aday belge okundu; {cand_count_now} aday kayıt inceleniyor…",
                }
            if pause_after_docs is not None and processed_this_run >= pause_after_docs:
                interrupted = True
                break

        if interrupted:
            cands_now = self.catalog.list_bulk_entity_candidates(task_id)
            evs_now = self.catalog.list_bulk_evidence_records(task_id)
            q_now = self.catalog.list_bulk_queue_items(task_id)
            done_now = sum(1 for q in q_now if q["scan_status"] == "done")
            unread_now = sum(1 for q in q_now if q["scan_status"] == "unreadable")
            self.catalog.update_bulk_research_plan(
                task_id,
                status="partial",
                phase="pass1",
                scanned_docs_count=done_now,
                unreadable_docs_count=unread_now,
                inspected_records_count=len(evs_now),
                error_message="Tarama kullanıcı/sistem tarafından duraklatıldı; kaldığı yerden devam edilebilir.",
            )
            self.task_registry.fail_step(task_id, "read", "Tarama kısmi aşamada durduruldu.", cancelled=bool(cancel_event.is_set()))
            self.task_registry.finish_task(
                task_id,
                status="partial",
                payload={
                    "status": "partial",
                    "bulk_task_id": task_id,
                    "scanned_docs": done_now,
                    "candidate_docs_total": cand_total,
                    "candidate_entities": len(cands_now),
                },
                model_name="bulk_research_pipeline",
            )
            partial_msg = (
                f"### Kısmi Toplu Araştırma ({done_now}/{cand_total} aday belge tarandı)\n\n"
                f"Tarama duraklatıldı; şu ana kadar **{len(cands_now)}** aday ve **{len(evs_now)}** kanıt kaydı kalıcı çalışma deposuna kaydedildi. "
                "**Devam et** ile kaldığınız belgeden devam edebilirsiniz."
            )
            partial_payload = finalize_contract_fields(
                mode="assistant",
                knowledge_type="archive",
                answer_text=partial_msg,
                citations=[],
                catalog=self.catalog,
                warnings=[f"Tarama kısmi tamamlandı ({done_now}/{cand_total} aday belge). Devam edilebilir."],
                file_exports=[],
                abstained=False,
                verified=False,
                cancelled=bool(cancel_event.is_set()),
                extra_coverage={
                    "task_id": task_id,
                    "bulk_task_id": task_id,
                    "resumable_bulk_task_id": task_id,
                    "bulk_phase": "pass1",
                    "scanned_docs": done_now,
                    "candidate_docs_total": cand_total,
                },
            )
            partial_payload.update(
                {
                    "task_id": task_id,
                    "question": question,
                    "answer_text": partial_msg,
                    "provider_used": "bulk_research_pipeline",
                    "status": "partial",
                    "pdf_export": None,
                }
            )
            partial_payload["coverage"]["elapsed_ms"] = round((time.perf_counter() - started_t) * 1000.0, 2)
            partial_payload["coverage"]["phase_timings_ms"] = timings.snapshot()
            yield {"type": "sources", "sources": []}
            yield {"type": "token", "delta": partial_msg}
            yield {"type": "done", "payload": partial_payload}
            return

        self.task_registry.complete_step(task_id, "read", output_data={"scanned_docs": done_so_far, "candidate_docs_total": cand_total})

        # Pass 2: Eksik alan / çelişki / adaşlık için hedefli ikinci arama
        self.catalog.update_bulk_research_plan(task_id, phase="pass2")
        self.task_registry.start_step(task_id, "calculate")
        yield {
            "type": "status",
            "stage": "calculate",
            "phase_timings_ms": timings.snapshot(),
            "task_id": task_id,
            "message": "Eksik alanlar ve çelişkili kayıtlar için ikinci geçiş doğrulaması yürütülüyor…",
        }
        re_searches = self._run_pass2_re_search_if_needed(
            task_id=task_id,
            plan=plan_cfg,
            cancel_event=cancel_event,
            timings=timings,
        )
        self.catalog.update_bulk_research_plan(
            task_id,
            re_search_count=int(plan_row.get("re_search_count") or 0) + re_searches,
        )
        yield {"type": "status", "stage": "validate", "task_id": task_id,
               "message": "Sonuçlar kaynak kanıtlarıyla karşılaştırılıyor…", "phase_timings_ms": timings.snapshot()}
        dataset = timings.call("verification", self._materialize_dataset, task_id=task_id, plan=plan_cfg)
        self.catalog.update_bulk_research_plan(
            task_id,
            phase="export",
            scanned_docs_count=dataset["summary"]["scanned_docs"],
            unreadable_docs_count=dataset["summary"]["unreadable_doc_count"],
            inspected_records_count=dataset["summary"]["inspected_records"],
            dataset_version=int(plan_row.get("dataset_version") or 0) + 1,
            dataset=dataset,
        )
        self.task_registry.complete_step(
            task_id,
            "calculate",
            output_data={
                "verified_entity_count": dataset["summary"]["verified_entity_count"],
                "re_search_count": re_searches,
            },
        )

        yield from self._export_and_finish(
            task_id=task_id,
            question=question,
            dataset=dataset,
            started_t=started_t,
            save_to_desktop=save_to_desktop,
            fail_excel_step=fail_excel_step,
            timings=timings,
        )

    def _export_and_finish(
        self,
        *,
        task_id: str,
        question: str,
        dataset: dict[str, Any],
        started_t: float,
        save_to_desktop: bool,
        fail_excel_step: bool,
        timings: PhaseTimings,
    ) -> Iterator[dict[str, Any]]:
        yield {
            "type": "status",
            "stage": "produce",
            "phase_timings_ms": timings.snapshot(),
            "task_id": task_id,
            "message": "Doğrulanmış satırlardan Excel (.xlsx) oluşturuluyor ve gerçek hücreler denetleniyor…",
        }
        cits = enrich_citations(dataset.get("citations") or [], self.catalog)
        export_info: Optional[dict[str, Any]] = None
        export_error: Optional[str] = None
        try:
            export_info = self._export_persisted_dataset(
                task_id=task_id,
                dataset=dataset,
                save_to_desktop=save_to_desktop,
                fail_excel_step=fail_excel_step,
            )
        except Exception as exc:
            export_error = str(exc)

        if export_info is not None:
            self.task_registry.start_step(task_id, "validate")
            self.task_registry.complete_step(task_id, "validate", output_data={"valid": True, "checked_rows": export_info["checked_rows"]})
            self.task_registry.start_step(task_id, "publish")
            self.task_registry.complete_step(task_id, "publish", output_data={"file_exports": [export_info]})
            self.catalog.update_bulk_research_plan(
                task_id,
                status="completed",
                phase="done",
                output_file=export_info,
                error_message=None,
                finished_at=_utc_now(),
            )
            self.catalog.cleanup_bulk_temporary_queues(task_id)

            ans_txt = timings.call("answer_generation", self.build_summary_markdown, dataset, export_info=export_info)
            elapsed_ms = round((time.perf_counter() - started_t) * 1000.0, 2)
            warnings_list: list[str] = []
            if dataset["summary"]["unreadable_doc_count"] > 0:
                warnings_list.append(
                    f"{dataset['summary']['unreadable_doc_count']} belge okunamadığı/indekslenmediği için Eksikler sayfasında listelendi."
                )
            contract = finalize_contract_fields(
                mode="assistant",
                knowledge_type="archive",
                answer_text=ans_txt,
                citations=cits,
                catalog=self.catalog,
                warnings=warnings_list,
                file_exports=[export_info],
                abstained=False,
                verified=True,
                extra_coverage={
                    "task_id": task_id,
                    "bulk_task_id": task_id,
                    "bulk_phase": "done",
                    "elapsed_ms": elapsed_ms,
                    "phase_timings_ms": timings.snapshot(),
                    "dataset_summary": dataset["summary"],
                },
            )
            self.task_registry.finish_task(
                task_id,
                status="completed",
                payload={
                    "status": "completed",
                    "provider_used": "bulk_research_pipeline",
                    "bulk_task_id": task_id,
                    "file_exports": [export_info],
                },
                source_versions=cits,
                metrics={
                    "elapsed_ms": elapsed_ms,
                    "scanned_docs": dataset["summary"]["scanned_docs"],
                    "verified_entity_count": dataset["summary"]["verified_entity_count"],
                    "re_search_count": dataset["summary"]["re_search_count"],
                },
                model_name="bulk_research_pipeline",
            )
            payload = {
                **contract,
                "task_id": task_id,
                "question": question,
                "answer_text": ans_txt,
                "provider_used": "bulk_research_pipeline",
                "abstained": False,
                "citations": contract["citations"],
                "file_exports": [export_info],
                "pdf_export": None,
                "security_notes": [
                    f"Toplu araştırma verisi sürüm {dataset['summary']['dataset_version']} ile sohbet ve Excel aynı kaynaktan üretildi."
                ],
                "task_progress": self.task_registry.estimate_progress(task_id),
            }
            yield {"type": "sources", "sources": contract["citations"]}
            yield {"type": "token", "delta": ans_txt}
            yield {"type": "done", "payload": payload}
            return

        # Excel başarısız oldu -> yarım dosya ASLA yayımlama, veri kümesini koru!
        self.task_registry.start_step(task_id, "validate")
        self.task_registry.fail_step(task_id, "validate", export_error or "Excel üretilemedi.")
        self.catalog.update_bulk_research_plan(
            task_id,
            status="partial",
            phase="export_failed",
            output_file=None,
            error_message=export_error,
        )
        self.task_registry.finish_task(
            task_id,
            status="partial",
            error_message=export_error,
            payload={
                "status": "partial",
                "provider_used": "bulk_research_pipeline",
                "bulk_task_id": task_id,
                "bulk_phase": "export_failed",
                "file_exports": [],
            },
            source_versions=cits,
            model_name="bulk_research_pipeline",
        )
        ans_txt = timings.call("answer_generation", self.build_summary_markdown, dataset, export_info=None, export_error=export_error)
        elapsed_ms = round((time.perf_counter() - started_t) * 1000.0, 2)
        contract = finalize_contract_fields(
            mode="assistant",
            knowledge_type="archive",
            answer_text=ans_txt,
            citations=cits,
            catalog=self.catalog,
            warnings=[f"Araştırma hazır, Excel üretilemedi: {export_error}"],
            file_exports=[],
            abstained=False,
            verified=False,
            extra_coverage={
                "task_id": task_id,
                "bulk_task_id": task_id,
                "resumable_bulk_task_id": task_id,
                "bulk_phase": "export_failed",
                "elapsed_ms": elapsed_ms,
                "phase_timings_ms": timings.snapshot(),
                "dataset_summary": dataset["summary"],
            },
        )
        payload = {
            **contract,
            "task_id": task_id,
            "question": question,
            "answer_text": ans_txt,
            "provider_used": "bulk_research_pipeline",
            "status": "partial",
            "file_exports": [],
            "pdf_export": None,
            "task_progress": self.task_registry.estimate_progress(task_id),
        }
        yield {"type": "sources", "sources": contract["citations"]}
        yield {"type": "token", "delta": ans_txt}
        yield {"type": "done", "payload": payload}
