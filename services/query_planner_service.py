"""İstanbulzemin AI — Soru Yönlendirme ve Araştırma Planlama Servisi (Faz 5).

Özellikler:
1. Soru Tipi ve Niyet Sınıflandırması:
   - Kesin Belge Araması (EXACT_DOCUMENT): "ABC-204 sözleşmesini bul", "dosyayı getir"
   - Bölüm Araması ve Genişletilmiş Okuma (SECTION_DEEP_READ): "Fore kazık şartları nelerdir?", "taşıma gücü"
   - Tam Belge Özeti ve Sentez (DOCUMENT_SUMMARY): "Bu raporun tamamını özetle", "genel özet"
   - Çoklu Belge Karşılaştırması (MULTI_DOCUMENT_COMPARE): "İki sözleşmeyi karşılaştır", "farkları neler"
   - Yapısal Veri & Hesaplama (STRUCTURED_ANALYTICS): "2024 toplam maaş ne kadar?", "toplam maliyet", "kaç TL"
   - Varlık ve İlişki Araştırması (ENTITY_RELATION): "Ahmet'in çalıştığı projeler neler?"
2. Proje Kodları ve Varlıkların Çıkarımı:
   - Tireli kodlar: IZM-2024-101, ABC-204, SPT-N30
   - Kişi isimleri, proje adları
3. Güvenlik ve Gizlilik Denetimi:
   - "bordro", "maas", "ücret" vb. anahtar kelimeler görüldüğünde CONFIDENTIAL işaretlenir.
4. Sınırlandırılmış Planlama (Bounded Planning):
   - max_steps: En fazla 5 adım
   - Adımlar sıralı, net ve doğrulanabilir hedefler içerir.
"""

from __future__ import annotations

import re
from typing import Optional

from models.catalog_model import normalize_turkish
from models.schemas import (
    ConfidentialityLevel,
    ResearchPlan,
    ResearchStrategy,
    SecurityPolicy,
)


class QueryPlannerService:
    """Faz 5 — Kullanıcı sorusunu analiz eden ve sınırlandırılmış araştırma planı oluşturan servis."""

    def __init__(self, security_policy: Optional[SecurityPolicy] = None) -> None:
        self.security_policy = security_policy or SecurityPolicy()

    def plan_query(self, query: str, max_steps: int = 5) -> ResearchPlan:
        """Kullanıcının sorusunu analiz ederek uygun stratejiyi ve adımları belirler."""
        clean_q = query.strip()
        norm_q = normalize_turkish(clean_q.lower())

        # 1. Kodlar ve Varlıklar
        codes = self._extract_project_codes(clean_q)
        entities = self._extract_entities(clean_q)

        # 2. Gizlilik Seviyesi
        confidentiality = self._detect_confidentiality(clean_q, norm_q)

        # 3. Strateji Belirleme
        strategy, requires_math = self._classify_strategy(clean_q, norm_q, codes)

        # 4. Adım Listesini Oluşturma (Sınırlandırılmış Plan)
        steps = self._generate_steps(strategy, codes, entities, requires_math)

        return ResearchPlan(
            query=clean_q,
            strategy=strategy,
            target_documents=codes,
            target_entities=entities,
            steps=steps[:max_steps],
            requires_math=requires_math,
            confidentiality=confidentiality,
            max_steps=max_steps,
        )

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
        # 'Ahmet', 'Kadıköy', 'Beşiktaş' gibi büyük harfle başlayan kelimeleri topla
        tokens = text.split()
        entities: list[str] = []
        skip_words = {"bu", "ve", "ile", "veya", "bir", "iki", "hangi", "nasil", "kac", "ne"}
        for t in tokens:
            clean_t = re.sub(r"[^\w]", "", t)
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
        # 1. Sayısal & Analitik (STRUCTURED_ANALYTICS) — yalnızca toplama/ortalama/simülasyon taleplerinde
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

        # 2. Çoklu Belge Karşılaştırması (MULTI_DOCUMENT_COMPARE)
        compare_keywords = ["karsilastir", "farklari", "kiyasla", "iki sozlesme", "hangisi daha"]
        if any(kw in norm_q for kw in compare_keywords) or (len(codes) >= 2 and "ile" in norm_q):
            return ResearchStrategy.MULTI_DOCUMENT_COMPARE, False

        # 3. Tam Belge Özeti (DOCUMENT_SUMMARY)
        summary_keywords = ["tamamini ozetle", "tum raporu ozetle", "genel ozet", "belgeyi ozetle", "belgesini ozetle", "ozetini cikar"]
        if any(kw in norm_q for kw in summary_keywords):
            return ResearchStrategy.DOCUMENT_SUMMARY, False

        # 4. Kesin Belge Araması (EXACT_DOCUMENT)
        exact_doc_keywords = [
            "sozlesmesini bul", "sozlesmesini getir",
            "belgesini getir", "belgesini bul",
            "dosyasini bul", "dosyasini getir",
            "raporu goster", "metnini getir",
        ]
        if any(kw in norm_q for kw in exact_doc_keywords) or (codes and len(norm_q.split()) <= 4):
            return ResearchStrategy.EXACT_DOCUMENT, False

        # 5. Varlık ve İlişki (ENTITY_RELATION)
        relation_keywords = ["calistigi projeler", "yer aldigi", "gorev tanimlari", "kimler", "iliskili belgeler"]
        if any(kw in norm_q for kw in relation_keywords):
            return ResearchStrategy.ENTITY_RELATION, False

        # 6. Bölüm Araması ve Genişletilmiş Okuma (SECTION_DEEP_READ)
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
