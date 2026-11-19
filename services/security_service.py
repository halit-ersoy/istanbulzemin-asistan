"""İstanbulzemin AI — Güvenlik, KVKK, Rol Yetkilendirme ve Yerel Model Denetimi (Faz 8).

Özellikler:
- Rol Bazlı Erişim Kontrolü (RBAC): Admin, Accountant, Engineer, Viewer.
  Confidential (Bordro, Maaş, Özlük) belgeleri yetkisiz kullanıcılardan gizleme.
- KVKK ve PII Koruması:
  TC Kimlik No (11 hane + algoritma doğrulaması), TR IBAN, telefon maskeleme.
- Yerel Model Zorunluluğu (Cloud Isolation Policy):
  Gizli belge veya kişisel veri içeren sorguların/metinlerin buluta (Gemini)
  gitmesini kesin olarak engelleyip yerel Ollama/Qwen modeline yönlendirme.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from models.catalog_model import CatalogModel
from models.schemas import (
    ConfidentialityLevel,
    SearchHit,
    UserProfile,
    UserRole,
)


# TC Kimlik Numarası Doğrulama Algoritması
def is_valid_tc_kimlik(tc_str: str) -> bool:
    """11 haneli T.C. Kimlik Numarasının resmi kontrol basamaklarını doğrular."""
    if not re.match(r"^[1-9]\d{10}$", tc_str):
        return False
    digits = [int(c) for c in tc_str]
    # 1. kural: 1, 3, 5, 7 ve 9. basamaklar toplamının 7 katından, 2, 4, 6 ve 8. basamaklar toplamı çıkarıldığında mod 10 = 10. basamak
    odd_sum = sum(digits[0:9:2])
    even_sum = sum(digits[1:8:2])
    tenth_digit = ((odd_sum * 7) - even_sum) % 10
    if digits[9] != tenth_digit:
        return False
    # 2. kural: İlk 10 basamağın toplamının mod 10'u = 11. basamak
    if sum(digits[:10]) % 10 != digits[10]:
        return False
    return True


class SecurityService:
    """Faz 8 Güvenlik, KVKK maskeleme, rol yetkilendirme ve yerel AI zorunluluk servisi."""

    TC_REGEX = re.compile(r"\b([1-9]\d{10})\b")
    IBAN_REGEX = re.compile(r"\b(TR\d{2}(?:[ \t]?[0-9A-Z]{4}){5}[ \t]?[0-9A-Z]{2})\b", re.IGNORECASE)
    PHONE_REGEX = re.compile(r"\b(0?5\d{2}[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2})\b")

    def __init__(self, catalog: Optional[CatalogModel] = None) -> None:
        self.catalog = catalog

    # ------------------------------------------------------------------------
    # 1. Rol Bazlı Erişim Denetimi (RBAC)
    # ------------------------------------------------------------------------

    def can_user_access_document(self, user: UserProfile, confidentiality: ConfidentialityLevel) -> bool:
        """Kullanıcının verilen gizlilik seviyesindeki belgeye erişim yetkisi olup olmadığını denetler."""
        return user.can_access_document(confidentiality)

    def filter_documents_for_user(
        self,
        documents: list[dict[str, Any]],
        user: UserProfile,
    ) -> list[dict[str, Any]]:
        """Belge listesini kullanıcının yetki düzeyine göre filtreler."""
        if user.role in (UserRole.ADMIN, UserRole.ACCOUNTANT) or user.can_view_confidential:
            return documents
        
        filtered = []
        for doc in documents:
            conf_str = doc.get("confidentiality", ConfidentialityLevel.INTERNAL.value)
            try:
                conf = ConfidentialityLevel(conf_str)
            except ValueError:
                conf = ConfidentialityLevel.INTERNAL
            if self.can_user_access_document(user, conf):
                filtered.append(doc)
        return filtered

    def filter_search_hits_for_user(
        self,
        hits: list[SearchHit],
        user: UserProfile,
        doc_confidentiality_map: Optional[dict[int, ConfidentialityLevel]] = None,
    ) -> list[SearchHit]:
        """Arama sonuçlarını (SearchHit) kullanıcının yetkisine göre filtreler."""
        if user.role in (UserRole.ADMIN, UserRole.ACCOUNTANT) or user.can_view_confidential:
            return hits

        filtered = []
        for hit in hits:
            conf = ConfidentialityLevel.INTERNAL
            if doc_confidentiality_map and hit.doc_id in doc_confidentiality_map:
                conf = doc_confidentiality_map[hit.doc_id]
            elif self.catalog:
                doc = self.catalog.get_document_by_id(hit.doc_id)
                if doc:
                    try:
                        conf = ConfidentialityLevel(doc.get("confidentiality", ConfidentialityLevel.INTERNAL.value))
                    except ValueError:
                        conf = ConfidentialityLevel.INTERNAL

            if self.can_user_access_document(user, conf):
                filtered.append(hit)
        return filtered

    # ------------------------------------------------------------------------
    # 2. KVKK ve Kişisel Veri (PII) Tespiti ve Maskeleme
    # ------------------------------------------------------------------------

    def detect_pii(self, text: str) -> dict[str, list[str]]:
        """Metin içindeki TC Kimlik, IBAN ve telefon numaralarını tespit eder."""
        found_tcs: list[str] = []
        for match in self.TC_REGEX.finditer(text):
            tc = match.group(1)
            if is_valid_tc_kimlik(tc):
                found_tcs.append(tc)

        ibans = [m.group(1) for m in self.IBAN_REGEX.finditer(text)]
        phones = [m.group(1) for m in self.PHONE_REGEX.finditer(text)]

        return {
            "tc_kimlik": found_tcs,
            "iban": ibans,
            "phone": phones,
        }

    def has_pii(self, text: str) -> bool:
        """Metinde herhangi bir PII verisi olup olmadığını hızlıca kontrol eder."""
        pii = self.detect_pii(text)
        return any(len(v) > 0 for v in pii.values())

    def mask_pii(self, text: str) -> str:
        """Metindeki tüm TC Kimlik, IBAN ve telefon bilgilerini KVKK uyumlu şekilde maskeler."""
        # 1. TC Kimlik Maskeleme: 12345678901 -> 123*****901
        def _mask_tc(match: re.Match[str]) -> str:
            val = match.group(1)
            if is_valid_tc_kimlik(val):
                return val[:3] + "*****" + val[8:]
            return val

        result = self.TC_REGEX.sub(_mask_tc, text)

        # 2. IBAN Maskeleme: boşluklu veya bitişik -> TR12 **** **** **** **** **** 34
        def _mask_iban(match: re.Match[str]) -> str:
            compact = re.sub(r"\s+", "", match.group(1)).upper()
            return compact[:4] + " **** **** **** **** **** " + compact[-2:]

        result = self.IBAN_REGEX.sub(_mask_iban, result)

        # 3. Telefon Maskeleme: 0532 123 45 67 -> 0532 *** ** 67
        def _mask_phone(match: re.Match[str]) -> str:
            val = match.group(1)
            prefix = val[:4].strip() if val.startswith("0") else val[:3].strip()
            return prefix + " *** ** " + val[-2:]

        result = self.PHONE_REGEX.sub(_mask_phone, result)
        return result

    # ------------------------------------------------------------------------
    # 3. Bulut İzolasyonu ve Yerel Model Zorunluluğu (Cloud Policy)
    # ------------------------------------------------------------------------

    def enforce_ai_routing(
        self,
        confidentiality: ConfidentialityLevel,
        content_sample: str = "",
        requested_provider: str = "gemini",
    ) -> tuple[str, bool, str]:
        """Gizlilik ve KVKK kurallarına göre model yönlendirmesini zorunlu kılar.
        
        Returns:
            (selected_provider, was_downgraded_to_local, reason)
        """
        # Kural 1: Belge CONFIDENTIAL ise ASLA buluta gidemez
        if confidentiality == ConfidentialityLevel.CONFIDENTIAL:
            if requested_provider.lower() != "ollama":
                return (
                    "ollama",
                    True,
                    "Güvenlik Kuralı İhlali Engellendi: CONFIDENTIAL (Gizli/Maaş/Bordro) belgeler yalnızca yerel Ollama modelinde işlenebilir.",
                )
            return "ollama", False, "Belge gizli; yerel model onaylandı."

        # Kural 2: İçerikte maskelenmemiş TC Kimlik veya IBAN tespit edilirse bulut engellenir
        if self.has_pii(content_sample):
            if requested_provider.lower() != "ollama":
                return (
                    "ollama",
                    True,
                    "KVKK Kuralı İhlali Engellendi: İçerikte kişisel veri (TC Kimlik / IBAN) tespit edildi; işlem yerel modele yönlendirildi.",
                )
            return "ollama", False, "Kişisel veri içeriyor; yerel model onaylandı."

        # Kural 3: Genel veya izinli internal veri ise talep edilen sağlayıcı kullanılabilir
        return requested_provider, False, "Erişim izinli."
