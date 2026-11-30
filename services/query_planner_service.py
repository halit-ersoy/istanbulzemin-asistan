"""İstanbulzemin AI — Soru Yönlendirme ve Araştırma Planlama Servisi (Faz 5 + 011).

Özellikler:
1. Soru Tipi ve Niyet Sınıflandırması:
   - Kesin Belge Araması (EXACT_DOCUMENT): "ABC-204 sözleşmesini bul", "dosyayı getir"
   - Bölüm Araması ve Genişletilmiş Okuma (SECTION_DEEP_READ): "Fore kazık şartları nelerdir?", "taşıma gücü"
   - Tam Belge Özeti ve Sentez (DOCUMENT_SUMMARY): "Bu raporun tamamını özetle", "genel özet"
   - Çoklu Belge Karşılaştırması (MULTI_DOCUMENT_COMPARE): "İki sözleşmeyi karşılaştır", "farkları neler"
   - Yapısal Veri & Hesaplama (STRUCTURED_ANALYTICS): "2024 toplam maaş ne kadar?", "toplam maliyet", "kaç TL"
   - Varlık ve İlişki Araştırması (ENTITY_RELATION): "Ahmet'in çalıştığı projeler neler?"
2. İstek Çözümleme, Kısıt Algılama ve Alt Sorulara Ayırma (011):
   - Kaynak kısıtları (`archive_only`, `web_requested`, `direct_no_lookup`, `auto`)
   - Çıktı kısıtları (`hour_only`, `timezone`, anlık saat vs belge tarihi ayrımı)
   - Varlık ve ayırt edici niteleyici (ilçe/şehir/kod) çıkarımı
   - Çok parçalı sorularda bağımsız doğrulanabilir alt sorular (`sub_questions`)
3. Güvenlik ve Gizlilik Denetimi:
   - "bordro", "maas", "ücret" vb. anahtar kelimeler görüldüğünde CONFIDENTIAL işaretlenir.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from models.catalog_model import normalize_turkish
from models.schemas import (
    ConfidentialityLevel,
    ResearchPlan,
    ResearchStrategy,
    SecurityPolicy,
)
from services.clock_service import infer_requested_timezone

_CLAUSE_SPLIT_RE = re.compile(r"\s*(?:\?+|;|\bve\b|\bayr[ıi]ca\b|\bhem\s+de\b)\s*", re.IGNORECASE)
_FILE_EXT_RE = re.compile(r"\b[\w\-.çğıöşüÇĞİÖŞÜ]+\.(?:txt|md|pdf|docx?|xlsx?|csv)\b", re.IGNORECASE)

_LEADING_FILLERS = {
    "merhaba", "selam", "lutfen", "bana", "acaba", "peki", "simdi", "ya",
    "yeni", "konu", "su", "bu", "o", "bir", "iki", "uc", "dort", "bes",
    "hangi", "nasil", "kac", "ne", "kim", "nerede", "nereye", "nereden",
}

_GENERIC_ENTITY_TOKENS = {
    "belge", "belgeyi", "belgenin", "belgesi", "belgeler", "belgeleri",
    "dosya", "dosyayi", "dosyanin", "dosyasi", "dosyalar", "dosyalari",
    "sozlesme", "sozlesmeyi", "sozlesmenin", "sozlesmesi", "sozlesmeler",
    "rapor", "raporu", "raporun", "raporlar", "tutanak", "tutanagi",
    "fatura", "faturasi", "bordro", "bordrosu", "tablo", "liste",
    "kayit", "kayitlar", "metin", "metni", "yazi", "yaziyi", "cumle", "cumleyi",
    "paragraf", "diger", "digeri", "oteki", "ayni", "yukaridaki", "onceki",
    "sonraki", "ikinci", "birinci", "ucuncu", "son", "ilk", "iki", "bir", "uc",
    "yil", "yili", "yilin", "yilda", "sene", "donem", "ay", "gun",
    "tutar", "tutari", "bedel", "bedeli", "maliyet", "maliyeti", "maas", "maasi",
    "ucret", "ucreti", "ozet", "ozeti", "ozetle", "karsilastir", "kiyasla",
    "hesapla", "listele", "bul", "getir", "goster", "anlat", "acikla",
    "bilgi", "hakkinda", "genel", "toplam", "ortalama", "proje", "projeler",
    "santiye", "personel", "calisan", "muhendis", "tekniker", "firma", "sirket",
    "merhaba", "nasilsin", "nasilsiniz", "selam", "iyiyim", "tesekkur", "tesekkurler",
    "sagol", "izin", "verilmis", "verildi", "mi", "mu", "mı", "mü",
    "arsiv", "web", "internet", "bedellerini", "farklari",
}

_CORPORATE_CUES_RE = re.compile(
    r"\b(?:"
    r"bizim|sirketimiz\w*|kurum\w*|firmamiz\w*|arsiv\w*|kayitlar\w*|eski\s+kayit\w*|"
    r"yaptigimiz|calistigimiz|ustlendigimiz|aldigimiz|imzaladigimiz|"
    r"sozlesme\w*|tutanak\w*|hakedis\w*|bordro\w*|maas\w*|ucret\w*|"
    r"santiye\w*|personel\w*|calisan\w*|bildirge\w*|belgemiz\w*|"
    r"raporumuz\w*|teklifimiz\w*|fatura\w*|iscimiz\w*|subemiz\w*"
    r")\b",
    re.IGNORECASE,
)

_PUBLIC_FACT_CUES_RE = re.compile(
    r"\b(?:"
    r"nerede\w*|hangi\s+ilce\w*|hangi\s+il\w*|hangi\s+sehir\w*|konum\w*|adres\w*|"
    r"tarihce\w*|tarihi\s+nedir|ne\s+zaman\s+(?:yapildi|insa|kuruldu|acildi)|"
    r"kim\s+(?:yapti|yaptirdi|insa\s+etti|kurdu)|mimar\w*|kurucusu|"
    r"ozellik\w*|hakkinda\s+(?:genel\s+)?bilgi|mevzuat\w*|yonetmelik\w*|standart\w*|"
    r"nedir|nelerdir|kac\s+yilinda|nufus\w*|rakim\w*|yuzolcum\w*"
    r")\b",
    re.IGNORECASE,
)

_DOC_REF_RE = re.compile(
    r"(?:\b[\w\-.]+\.(?:txt|md|pdf|docx?|xlsx?|csv)\b|"
    r"\b(?:belge\w*|dosya\w*|tutanak\w*|tutana[gğ]\w*|sozlesme\w*|rapor\w*|fatura\w*|bildirge\w*|dilekce\w*|yaz[ıi](?:s[ıi]|y[ıi]|da|dan|na|lar\w*|n[ıi]n)?|form\w*|ek\w*|teblig\w*)\b)",
    re.IGNORECASE,
)

_DOC_DATE_ASK_RE = re.compile(
    r"\b(?:tarihi\s+(?:nedir|ne|kac)|tarih\s+(?:nedir|ne)|duzenlenme\s+tarih\w*|imza\s+tarih\w*|"
    r"belge\s+tarih\w*|teslim\s+tarih\w*|rapor\s+tarih\w*|tutanak\s+tarih\w*)\b",
    re.IGNORECASE,
)

_CURRENT_TIME_RE = re.compile(
    r"\b(?:"
    r"saat\s+kac\w*|saati\s+(?:yaz|soyle|ver|goster|bildir)|"
    r"(?:su\s+an|simdi|guncel|anlik)\s+(?:saat|tarih)\w*|"
    r"saat\s+(?:su\s+an|simdi|nedir|ne)|"
    r"bugun(?:un)?\s+(?:tarih\w*|ayin\s+kac\w*|gunlerden\s+ne)|"
    r"kac\s+saat\s+oldu\s+degil|bugun\s+tarih\s+kac\w*|"
    r"what\s+time\s+is\s+it|current\s+time"
    r")\b",
    re.IGNORECASE,
)

_WORK_DURATION_RE = re.compile(
    r"\b(?:kac\s+saat\s+(?:calis\w*|sur\w*|egitim\w*)|mesai\s+saat\w*|calisma\s+saat\w*|saat\s+ucret\w*)\b",
    re.IGNORECASE,
)

_ARCHIVE_ONLY_RE = re.compile(
    r"\b(?:"
    r"(?:yalniz(?:ca)?|sadece)\s+(?:arsiv\w*|kurum\s+kayit\w*|kurumsal\s+kayit\w*|belgeler\w*|ic\s+kaynak\w*)|"
    r"internet\w*\s+(?:bakma|arama|kullanma|cikma)|web\w*\s+(?:bakma|arama|kullanma|kapali)|disa\s+cikma"
    r")\b",
    re.IGNORECASE,
)

_WEB_REQUESTED_RE = re.compile(
    r"\b(?:"
    r"internet(?:ten|te|e)?\s*(?:bak\w*|ara\w*|arastir\w*|bul\w*|kontrol\s+et\w*)|"
    r"web(?:'?den|den|de|ten|te|e)?\s*(?:bak\w*|ara\w*|arastir\w*|bul\w*)|"
    r"cevrimici\s+(?:ara\w*|bak\w*)|google\w*\s*(?:bak\w*|ara\w*)"
    r")\b",
    re.IGNORECASE,
)

_DIRECT_TEXT_TASK_RE = re.compile(
    r"\b(?:"
    r"duzelt|imla\w*|noktalama\w*|yazim\s+hatasi|cevir|tercume\s+et|"
    r"yeniden\s+yaz|kisalt|uzat|ozet\s+cikar|paragraf\s+haline\s+getir|duzenle"
    r")\b",
    re.IGNORECASE,
)

_CORP_WORK_CLAIM_RE = re.compile(
    r"\b(?:yaptigimiz|calistigimiz|bizim\s+.*?\bis|eski\s+kayit\w*|projemiz\w*|sozlesme\w*|arsiv\w*)\b",
    re.IGNORECASE,
)


def _strip_tr_case_suffix(word: str) -> str:
    return re.sub(r"['’][A-Za-zÇĞIÖŞÜçğıöşü]+$", "", str(word or "")).strip()


class QueryPlannerService:
    """Faz 5 + 011 — Kullanıcı sorusunu analiz eden ve sınırlandırılmış araştırma planı oluşturan servis."""

    def __init__(self, security_policy: Optional[SecurityPolicy] = None) -> None:
        self.security_policy = security_policy or SecurityPolicy()

    def plan_query(
        self,
        query: str,
        max_steps: int = 5,
        prepared_context: Optional[Any] = None,
    ) -> ResearchPlan:
        """Kullanıcının sorusunu analiz ederek strateji, kaynak/çıktı kısıtları ve alt soruları belirler."""
        clean_q = (query or "").strip()
        norm_q = normalize_turkish(clean_q.lower().replace("’", "'"))

        # 1. Kodlar, Varlıklar ve Bağlamdaki Aktif Konu
        codes = self._extract_project_codes(clean_q)
        entities = self._extract_entities(clean_q)
        target_entity, core_entity, qualifier = self._extract_target_entity_and_qualifier(
            clean_q,
            prepared_context=prepared_context,
        )
        if target_entity and target_entity not in entities:
            entities.insert(0, target_entity)

        # 2. Kaynak ve Çıktı Kısıtları
        source_constraint = self._detect_source_constraint(norm_q)
        output_constraints = self._detect_output_constraints(clean_q, norm_q)

        # 3. Gizlilik Seviyesi
        confidentiality = self._detect_confidentiality(clean_q, norm_q)

        # 4. Strateji Belirleme
        strategy, requires_math = self._classify_strategy(clean_q, norm_q, codes)

        # 5. Alt Sorular ve Başlangıç İşlem Kayıtları
        sub_questions = self._decompose_sub_questions(
            clean_q=clean_q,
            norm_q=norm_q,
            source_constraint=source_constraint,
            output_constraints=output_constraints,
            target_entity=target_entity,
            core_entity=core_entity,
            qualifier=qualifier,
            requires_math=requires_math,
            codes=codes,
        )

        # 6. Adım Listesini Oluşturma (Sınırlandırılmış Plan)
        steps = self._generate_steps(strategy, codes, entities, requires_math)
        if sub_questions and (len(sub_questions) >= 2 or source_constraint == "direct_no_lookup"):
            sq_steps = [
                f"{idx}. [{sq['info_kind']} -> {'/'.join(sq['recommended_sources']) or 'direct'}] {sq['question']}"
                for idx, sq in enumerate(sub_questions[:max_steps], start=1)
            ]
            steps = sq_steps

        return ResearchPlan(
            query=clean_q,
            strategy=strategy,
            target_documents=codes,
            target_entities=entities,
            steps=steps[:max_steps],
            requires_math=requires_math,
            confidentiality=confidentiality,
            max_steps=max_steps,
            source_constraint=source_constraint,
            output_constraints=output_constraints,
            sub_questions=sub_questions,
        )

    def _detect_source_constraint(self, norm_q: str) -> str:
        if _ARCHIVE_ONLY_RE.search(norm_q):
            return "archive_only"
        if _WEB_REQUESTED_RE.search(norm_q):
            return "web_requested"
        # Kaynak/arama/hesap/saat gerektirmeyen saf metin düzenleme tespiti:
        # "Yeni konu:" gibi önekleri soy ve tırnak içi/iki nokta sonrası kullanıcı metnindeki kurum sözcüklerini yoksay.
        body_q = re.sub(r"^(?:yeni\s+konu|konu)\s*[:\-]\s*", "", norm_q).strip()
        has_quote = bool(re.search(r"(['\"]).+?\1", body_q))
        unquoted_body = re.sub(r"(['\"])(?:\\.|(?!\1).)*\1", " ", body_q).strip()
        has_colon_payload = ":" in unquoted_body
        instr_head = unquoted_body.split(":", 1)[0].strip() if has_colon_payload else unquoted_body
        has_inline_text_ref = bool(
            has_quote
            or has_colon_payload
            or re.search(r"\b(?:su|bu)\s+(?:metn\w*|cuml\w*|paragraf\w*|yaziy\w*)\b", instr_head)
        )
        if (
            _DIRECT_TEXT_TASK_RE.search(instr_head)
            and has_inline_text_ref
            and not _DOC_REF_RE.search(instr_head)
            and not _CORPORATE_CUES_RE.search(instr_head)
            and not _CURRENT_TIME_RE.search(instr_head)
        ):
            return "direct_no_lookup"
        return "auto"

    def _detect_output_constraints(self, clean_q: str, norm_q: str) -> dict[str, Any]:
        has_file_ext = bool(_FILE_EXT_RE.search(clean_q))
        has_doc_ref = has_file_ext or bool(_DOC_REF_RE.search(norm_q))
        is_work_dur = bool(_WORK_DURATION_RE.search(norm_q))
        raw_time_hit = bool(_CURRENT_TIME_RE.search(norm_q))
        explicit_now_adverb = bool(
            re.search(r"\b(?:su\s+an|simdi|anlik|saat\s+kac\w*|bugun(?:un)?)\b", norm_q)
        )
        specific_doc_date_ask = bool(
            re.search(
                r"\b(?:duzenlenme\s+tarih\w*|imza\s+tarih\w*|belge\s+tarih\w*|teslim\s+tarih\w*|rapor\s+tarih\w*|tutanak\s+tarih\w*)\b",
                norm_q,
            )
        )
        is_doc_date = bool(
            (
                has_doc_ref
                and re.search(
                    r"\b(?:tarihi\s+(?:nedir|ne|kac)|tarih\s+(?:nedir|ne|kac)|"
                    r"hangi\s+tarih\w*|ne\s+zaman\s+(?:duzenlen\w*|imzalan\w*|yayimlan\w*|hazirlan\w*)|"
                    r"(?:belgenin|dosyanin|tutanagin|raporun|sozlesmenin)\s+tarih\w*)\b",
                    norm_q,
                )
            )
            or specific_doc_date_ask
            or (_DOC_DATE_ASK_RE.search(norm_q) and not explicit_now_adverb and not raw_time_hit)
        )
        # "bugun" / "su an" gibi acik anlik zaman zarfi varsa belge tarihiyle karistirma;
        # tersine belge/ekim/dogum/egitim tarihiyse asla sistem saati sayma.
        is_current_time = bool(raw_time_hit and not is_work_dur and (not is_doc_date or ("saat" in norm_q and explicit_now_adverb)))
        if is_doc_date and not re.search(r"\bsaat\s+kac\w*\b", norm_q):
            is_current_time = False

        hour_only = bool(
            is_current_time
            and re.search(r"\b(?:sadece|yalniz(?:ca)?)\s+saat\w*\b", norm_q)
            and "tarih" not in norm_q
        )
        tz_name = infer_requested_timezone(clean_q)
        return {
            "is_current_time_query": is_current_time,
            "is_document_date_query": is_doc_date,
            "hour_only": hour_only,
            "timezone": tz_name,
        }

    def _extract_target_entity_and_qualifier(
        self,
        text: str,
        *,
        prepared_context: Optional[Any] = None,
    ) -> tuple[Optional[str], Optional[str], Optional[str]]:
        """Sorudaki ana yer/kurum/konu öbeğini ve varsa ayırt edici niteleyicisini (ilçe/şehir/kod) çıkarır."""
        clean = " ".join((text or "").split()).strip()
        if not clean:
            return None, None, None

        # 1. Büyük harfle başlayan çok sözcüklü ad öbeklerini topla
        skip_cap_roots = {
            "peki", "yeni", "konu", "merhaba", "selam", "lutfen", "acaba", "simdi",
            "saat", "sadece", "yalniz", "yalnizca", "bugun", "yarin", "dun",
            "bu", "su", "o", "bizim", "burada", "orada", "oraya", "buraya", "orasi", "burasi",
            "internet", "web", "arsiv", "hangi", "nerede", "nedir", "kimdir", "kac",
            "diger", "oteki", "ayni", "bir", "iki", "uc", "dort", "bes",
            "ikinci", "ilk", "birinci", "ucuncu", "son",
            "onceki", "sonraki", "yukaridaki", "belge", "dosya", "sozlesme", "rapor",
            "tutanak", "durum", "ozet", "firma", "sirket", "proje", "personel",
            "calisan", "tarih", "yil", "sene", "donem", "soru", "cevap", "yanit",
            "tablo", "liste", "kisi", "bunun", "sunun", "onun", "bunlar", "sunlar", "onlar",
            "farkli", "baska", "tum", "herkes", "butun", "nasilsin", "nasilsiniz",
            "tesekkur", "tesekkurler", "sagol",
        }
        def _is_generic_cap_word(word_txt: str) -> bool:
            nw = normalize_turkish(word_txt.lower()).rstrip(".,;:")
            if not nw:
                return True
            if nw in skip_cap_roots or nw in _GENERIC_ENTITY_TOKENS:
                return True
            if _DOC_REF_RE.fullmatch(nw) or _PUBLIC_FACT_CUES_RE.fullmatch(nw):
                return True
            return False

        phrase_matches = re.findall(
            r"(?:[A-ZÇĞİÖŞÜ][a-zçğıöşü0-9'’-]+(?:\s+(?:ve|ile|de|da)?\s*[A-ZÇĞİÖŞÜ][a-zçğıöşü0-9'’-]+)*)",
            clean,
        )
        best_phrase: Optional[str] = None
        for pm in phrase_matches:
            words = [_strip_tr_case_suffix(w) for w in pm.split()]
            while words and _is_generic_cap_word(words[0]):
                words.pop(0)
            while words and (
                words[-1].lower() in {"ve", "ile", "de", "da", "ise"}
                or _is_generic_cap_word(words[-1])
            ):
                words.pop()
            if not words:
                continue
            cand = " ".join(words).strip()
            if len(cand) < 4:
                continue
            if len(words) == 1:
                nw_single = normalize_turkish(cand.lower())
                if _CORPORATE_CUES_RE.fullmatch(nw_single) or _CURRENT_TIME_RE.fullmatch(nw_single):
                    continue
            # İlk anlamlı çok sözcüklü öbeği (veya en uzun yer/kurum öbeğini) seç
            if best_phrase is None or len(words) > len(best_phrase.split()):
                best_phrase = cand

        # 2. Küçük harfli cümlelerde özneyi soru ekinden önce yapısal olarak kurtar (yalnızca açık varlık/yer sorusuysa)
        if best_phrase is None:
            norm = normalize_turkish(clean.lower().replace("’", "'"))
            has_doc_or_corp_ref = bool(_FILE_EXT_RE.search(clean) or _DOC_REF_RE.search(norm) or _CORPORATE_CUES_RE.search(norm))
            cue_split_re = re.compile(
                r"\b(?:nerede\w*|tarihce\w*|nedir|nelerdir|kimdir|kimlerdir|hakkinda|bizim\s+burada|oraya|buraya|var\s+mi|ne\s+is)\b"
            )
            if not has_doc_or_corp_ref and not _CURRENT_TIME_RE.search(norm) and cue_split_re.search(norm):
                stripped = re.sub(r"^(?:yeni\s+konu|konu)\s*[:\-]\s*", "", norm).strip()
                head = cue_split_re.split(stripped, maxsplit=1)[0].strip(" ,;:-?.")
                h_tokens = [
                    t for t in head.split()
                    if t and t not in _LEADING_FILLERS and not re.fullmatch(r"\d+", t)
                ]
                non_generic = [t for t in h_tokens if t not in _GENERIC_ENTITY_TOKENS]
                if 2 <= len(h_tokens) <= 5 and non_generic and len(non_generic) == len(h_tokens):
                    best_phrase = " ".join(w.capitalize() for w in h_tokens)

        # 3. Takip cümlesi ("oraya", "buraya", "eski kayıtlarımız") ise bağlamdan devral
        norm_clean = normalize_turkish(clean.lower().replace("’", "'"))
        has_anaphora = bool(re.search(r"\b(?:oraya|orada|orasi|oranin|buraya|burada|burasi|bunun|ilgili\s+eski)\b", norm_clean))
        if best_phrase is None and has_anaphora and prepared_context is not None:
            ctx_u = getattr(prepared_context, "context_used", None) or {}
            sess_sum = getattr(prepared_context, "session_summary", None) or ctx_u.get("session_summary") or {}
            carried_place = (
                ctx_u.get("active_place")
                or (sess_sum.get("entities") or {}).get("current_place")
                or (sess_sum.get("entities") or {}).get("current_topic")
            )
            if carried_place:
                best_phrase = str(carried_place).strip()

        if not best_phrase:
            return None, None, None

        tokens = best_phrase.split()
        core_entity = best_phrase
        qualifier: Optional[str] = None
        # 3+ sözcüklü yer/kurum öbeğinde baştaki lokasyon/niteleyiciyi ayır (örn. "Bayrampaşa Yeşil Cami" -> qualifier="Bayrampaşa", core="Yeşil Cami")
        if len(tokens) >= 3:
            qualifier = tokens[0]
            core_entity = " ".join(tokens[1:])
        return best_phrase, core_entity, qualifier

    def _decompose_sub_questions(
        self,
        *,
        clean_q: str,
        norm_q: str,
        source_constraint: str,
        output_constraints: dict[str, Any],
        target_entity: Optional[str],
        core_entity: Optional[str],
        qualifier: Optional[str],
        requires_math: bool,
        codes: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        if output_constraints.get("is_current_time_query"):
            return [
                {
                    "id": "sq_1",
                    "question": clean_q,
                    "info_kind": "system_clock",
                    "recommended_sources": ["clock"],
                    "target_entity": output_constraints.get("timezone") or "Europe/Istanbul",
                    "core_entity": None,
                    "qualifier": output_constraints.get("timezone"),
                    "status": "pending",
                    "evidence_source": None,
                    "result_summary": "",
                    "gap": "",
                }
            ]

        if source_constraint == "direct_no_lookup":
            return [
                {
                    "id": "sq_1",
                    "question": clean_q,
                    "info_kind": "general_text",
                    "recommended_sources": [],
                    "target_entity": target_entity,
                    "core_entity": core_entity,
                    "qualifier": qualifier,
                    "status": "pending",
                    "evidence_source": None,
                    "result_summary": "",
                    "gap": "",
                }
            ]

        # Önce soru/noktalı virgül/virgül/ve ile anlamlı alt tümcelere böl
        raw_parts = [
            p.strip(" ,;.")
            for p in re.split(r"\s*(?:\?+|;|\s*,\s*|\s+\bve\b\s+|\s+\bayr[ıi]ca\b\s+|\s+\bhem\s+de\b\s+)\s*", clean_q, flags=re.IGNORECASE)
            if p and p.strip(" ,;.")
        ]

        # Tek parça değilse, zamir ("burada", "oraya") içeren veya öznesiz kalan parçaları hedef varlıkla birleştir;
        # salt kişi adı listesi virgüllerini (örn. "Ahmet Yılmaz, Mehmet Kaya") alt soru olarak bölme!
        clauses: list[str] = []
        if len(raw_parts) >= 2:
            question_clause_count = sum(
                1
                for p in raw_parts
                if _PUBLIC_FACT_CUES_RE.search(normalize_turkish(p.lower()))
                or _CORPORATE_CUES_RE.search(normalize_turkish(p.lower()))
                or re.search(r"\b(?:nedir|nelerdir|nerede|var\s+mi|nasil|kac|ne)\b", normalize_turkish(p.lower()))
            )
            if question_clause_count >= 2:
                for idx, part in enumerate(raw_parts):
                    p_norm = normalize_turkish(part.lower())
                    if not re.search(r"\b(?:nedir|nelerdir|nerede|var\s+mi|nasil|kac|ne|tarihce|yapti|is|kayit)\b", p_norm):
                        # Eksik yüklem varsa sonrakiyle birleşecek öznedir
                        if idx + 1 < len(raw_parts):
                            raw_parts[idx + 1] = f"{part} {raw_parts[idx + 1]}"
                            continue
                    clauses.append(part)
        if not clauses:
            clauses = [clean_q]

        sub_questions: list[dict[str, Any]] = []
        for idx, clause in enumerate(clauses, start=1):
            c_norm = normalize_turkish(clause.lower().replace("’", "'"))
            eff_clause = clause
            if target_entity and normalize_turkish(target_entity.lower()) not in c_norm:
                eff_clause = f"{target_entity} — {clause}"

            c_corp_norm = _ARCHIVE_ONLY_RE.sub(" ", c_norm)
            has_corp = (
                bool(_CORPORATE_CUES_RE.search(c_corp_norm))
                or bool(_FILE_EXT_RE.search(clause))
                or bool(_DOC_REF_RE.search(c_corp_norm))
                or bool(codes)
                or bool(output_constraints.get("is_document_date_query"))
            )
            has_pub = bool(_PUBLIC_FACT_CUES_RE.search(c_norm))
            has_person = bool(re.search(r"\b(?:kimdir|kimddir|kimlerdir|tc|tckn|sgk|sicil|aktif\s+calisma)\b", c_norm))

            is_doc_date_ask = bool(output_constraints.get("is_document_date_query"))
            has_clause_doc_ref = bool(_FILE_EXT_RE.search(clause) or _DOC_REF_RE.search(c_corp_norm) or codes)

            if has_corp and (_CORP_WORK_CLAIM_RE.search(c_corp_norm) or is_doc_date_ask or has_clause_doc_ref):
                info_kind = "corporate_archive"
            elif has_corp and not has_pub:
                info_kind = "corporate_archive"
            elif has_person and not has_pub:
                info_kind = "person_lookup"
            elif requires_math:
                info_kind = "calculation"
            elif has_pub or target_entity:
                info_kind = "public_fact"
            elif source_constraint == "archive_only":
                info_kind = "corporate_archive"
            elif source_constraint == "web_requested":
                info_kind = "public_fact"
            else:
                # Sohbet / selamlaşma veya harici arama gerektirmeyen genel ifade
                info_kind = "general_text"

            if source_constraint == "archive_only":
                rec_sources = ["archive"]
            elif source_constraint == "web_requested":
                rec_sources = ["archive"] if info_kind in {"corporate_archive", "person_lookup"} else ["web"]
            elif info_kind == "general_text":
                rec_sources = []
            elif info_kind in {"corporate_archive", "person_lookup"}:
                rec_sources = ["archive"]
            elif info_kind == "calculation":
                rec_sources = ["archive", "python"]
            else:
                # Kamusal sorularda bile önce arşiv kontrol edilir; yetersiz kalırsa web devreye girer
                rec_sources = ["archive", "web"]

            sub_questions.append(
                {
                    "id": f"sq_{idx}",
                    "question": eff_clause,
                    "clause": clause,
                    "info_kind": info_kind,
                    "recommended_sources": rec_sources,
                    "target_entity": target_entity,
                    "core_entity": core_entity,
                    "qualifier": qualifier,
                    "status": "pending",
                    "evidence_source": None,
                    "result_summary": "",
                    "gap": "",
                }
            )
        return sub_questions

    def _extract_project_codes(self, text: str) -> list[str]:
        """Tireli ve rakam içeren proje/sözleşme kodlarını yakalar (örn. IZM-2024-101, ABC-204, SPT-N30).
        Yİ-ÜFE, E-DEVLET gibi salt harf kısaltmalarını ve 2015-08-04 / 2024-03 gibi ISO tarihleri proje kodu saymaz.
        """
        pattern = (
            r"(?<![A-Za-zÇĞİÖŞÜçğıöşü0-9])"
            r"[A-ZÇĞİÖŞÜ0-9]{1,8}-[A-ZÇĞİÖŞÜ0-9]{2,6}(?:-[A-ZÇĞİÖŞÜ0-9]{2,6})*"
            r"(?![A-Za-zÇĞİÖŞÜçğıöşü0-9])"
        )
        matches = re.findall(pattern, text, re.IGNORECASE)
        codes = [
            m.upper()
            for m in matches
            if any(ch.isdigit() for ch in m)
            and not re.fullmatch(r"(?:19|20)\d{2}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?", m)
        ]
        return list(dict.fromkeys(codes))

    def _extract_entities(self, text: str) -> list[str]:
        """Soru içerisindeki kişi veya kurum varlık adaylarını yakalar."""
        tokens = text.split()
        entities: list[str] = []
        skip_words = {"bu", "ve", "ile", "veya", "bir", "iki", "hangi", "nasil", "kac", "ne", "peki", "yeni", "konu"}
        for t in tokens:
            clean_t = _strip_tr_case_suffix(re.sub(r"[^\w'’-]", "", t))
            if clean_t and clean_t[0].isupper() and clean_t.lower() not in skip_words:
                if len(clean_t) >= 3 and not re.match(r"^[0-9]+$", clean_t):
                    entities.append(clean_t)
        return list(dict.fromkeys(entities))

    def _detect_confidentiality(self, clean_q: str, norm_q: str) -> ConfidentialityLevel:
        """Soruda bordro, maaş, KVKK/PII veya mali gizlilik terimleri varsa CONFIDENTIAL belirler."""
        from pathlib import Path
        from services.security_service import SecurityService

        if self.security_policy.classify_confidentiality(Path("query.txt"), clean_q) == ConfidentialityLevel.CONFIDENTIAL:
            return ConfidentialityLevel.CONFIDENTIAL
        if SecurityService().has_pii(clean_q):
            return ConfidentialityLevel.CONFIDENTIAL
        confidential_terms = ["maas", "bordro", "ucret", "prim", "hakedis", "personel maliyet", "ozluk", "kvkk", "gizli"]
        for term in confidential_terms:
            if term in norm_q:
                return ConfidentialityLevel.CONFIDENTIAL
        return ConfidentialityLevel.INTERNAL

    def _classify_strategy(
        self,
        clean_q: str,
        norm_q: str,
        codes: list[str],
    ) -> tuple[ResearchStrategy, bool]:
        """Sorunun dilsel kalıplarına göre yönlendirme stratejisini seçer."""
        strict_math_ops = [
            "hesapla", "ortalama", "simule", "simulasyon",
            "en yuksek", "en dusuk", "zam projeksiyon", "zam orani", "kac adet",
        ]
        math_ops = strict_math_ops + ["toplam"]
        math_domains = [
            "maas", "maliyet", "zam", "tl", "fatura", "hakedis", "butce", "bordro",
            "anapara", "faiz", "kira", "leasing", "taksit", "vergi", "gider", "tutar", "bedel",
        ]
        has_strict_math = any(kw in norm_q for kw in strict_math_ops)
        has_math = any(kw in norm_q for kw in math_ops)
        is_spreadsheet_targeted = any(
            m in norm_q for m in (".xlsx", ".xls", ".csv", "sayfasinda", "sayfasindaki", "tablosunda", "tablosundaki", "satir", "sutun")
        )
        is_single_doc_field_lookup = (not has_strict_math) and (not is_spreadsheet_targeted) and (
            any(ext in norm_q for ext in (".pdf", ".docx", ".doc"))
            or any(
                p in norm_q
                for p in (
                    "odenecek toplam", "genel toplam", "kdv dahil toplam", "vergi dahil toplam",
                    "faturada ", "faturasinda ", "sozlesmede ", "tebligde ", "raporda ", "dilekcede ",
                )
            )
        )
        if has_math and not is_single_doc_field_lookup and any(w in norm_q for w in math_domains):
            return ResearchStrategy.STRUCTURED_ANALYTICS, True

        compare_keywords = ["karsilastir", "farklari", "kiyasla", "iki sozlesme", "hangisi daha"]
        if any(kw in norm_q for kw in compare_keywords) or (len(codes) >= 2 and "ile" in norm_q):
            return ResearchStrategy.MULTI_DOCUMENT_COMPARE, False

        summary_keywords = ["tamamini ozetle", "tum raporu ozetle", "genel ozet", "belgeyi ozetle", "belgesini ozetle", "ozetini cikar"]
        if any(kw in norm_q for kw in summary_keywords):
            return ResearchStrategy.DOCUMENT_SUMMARY, False

        exact_doc_keywords = [
            "sozlesmesini bul", "sozlesmesini getir",
            "belgesini getir", "belgesini bul",
            "dosyasini bul", "dosyasini getir",
            "raporu goster", "metnini getir",
        ]
        if any(kw in norm_q for kw in exact_doc_keywords) or (codes and len(norm_q.split()) <= 4):
            return ResearchStrategy.EXACT_DOCUMENT, False

        relation_keywords = ["calistigi projeler", "yer aldigi", "gorev tanimlari", "kimler", "iliskili belgeler"]
        if any(kw in norm_q for kw in relation_keywords):
            return ResearchStrategy.ENTITY_RELATION, False

        deep_read_keywords = ["anlat", "nedir", "nelerdir", "kimdir", "sartlari", "parametreleri", "nasil", "acikla", "hukumleri"]
        if any(kw in norm_q for kw in deep_read_keywords):
            return ResearchStrategy.SECTION_DEEP_READ, False

        return ResearchStrategy.HYBRID_GENERAL, has_math

    def _generate_steps(
        self,
        strategy: ResearchStrategy,
        codes: list[str],
        entities: list[str],
        requires_math: bool,
    ) -> list[str]:
        """Stratejiye göre yürütülecek araştırma adımlarını planlar."""
        if strategy == ResearchStrategy.EXACT_DOCUMENT:
            code_str = codes[0] if codes else "hedef belge"
            return [
                f"1. '{code_str}' kodlu hedef belgeyi katalogda doğrudan tespit et.",
                "2. Belgenin aktif sürümünü, dosya yolunu ve sağlık durumunu doğrula.",
                "3. Belgenin Seviye 1 Belge Anlam Kartını ve içindekiler haritasını çek.",
            ]

        if strategy == ResearchStrategy.DOCUMENT_SUMMARY:
            code_str = codes[0] if codes else "hedef belge"
            return [
                f"1. '{code_str}' belgesinin Seviye 1 Belge Anlam Kartını getir.",
                "2. Belgeye ait tüm Seviye 2 Bölüm Anlam Kartlarını hiyerarşik sırayla topla.",
                "3. Bölüm özetlerini sentezleyerek bütüncül belge özetini ve kritik parametreleri oluştur.",
            ]

        if strategy == ResearchStrategy.MULTI_DOCUMENT_COMPARE:
            return [
                "1. Karşılaştırılacak hedef belgeleri ve bölümleri paralel olarak tespit et.",
                "2. Her belgenin ilgili maddelerini (Seviye 2 & 3) yan yana getir.",
                "3. Teslim süreleri, bedeller, cezai şartlar ve teknik kapsam farklarını matris olarak karşılaştır.",
            ]

        if strategy == ResearchStrategy.SECTION_DEEP_READ:
            return [
                "1. Sorgu konusuyla en alakalı Seviye 2 Bölüm Anlam Kartlarını hibrit arama ile bul.",
                "2. En yüksek skorlu bölümün üst-alt metin bağlamını (Seviye 3 parçalar) genişleterek oku.",
                "3. Kritik parametreleri ve istisnaları orijinal kaynak alıntılarıyla sentezle.",
            ]

        if strategy == ResearchStrategy.STRUCTURED_ANALYTICS:
            return [
                "1. İlgili veri sayfalarını ve Excel/Bordro hücre tablolarını tespit et.",
                "2. İstenen sayısal değişkenleri (maaş, tutar, oran) yapısal olarak ayıkla.",
                "3. Python/SQL matematik motorunu çalıştırarak hesaplamayı %100 doğrulukla tamamla.",
                "4. Sonuçları kaynak hücre adresleriyle (Dosya -> Sayfa -> Hücre) özetle.",
            ]

        if strategy == ResearchStrategy.ENTITY_RELATION:
            entity_str = entities[0] if entities else "hedef varlık"
            return [
                f"1. '{entity_str}' varlığının geçtiği tüm belgeleri ve sözleşmeleri listele.",
                "2. İlgili belgelerdeki görev, unvan ve yetki maddelerini tespit et.",
                "3. Varlık ile projeler arasındaki doğrulanabilir ilişkileri haritala.",
            ]

        return [
            "1. Üç seviyeli hibrit arama motoru ile en alakalı belge ve bölümleri getir.",
            "2. Bulunan kanıtları ve orijinal alıntıları değerlendir.",
            "3. Kaynaklı cevabı oluştur.",
        ]
