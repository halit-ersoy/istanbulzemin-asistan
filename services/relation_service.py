"""İstanbulzemin AI — Belgeler Arası İlişkisel Zekâ Servisi (Faz 7).

Özellikler:
1. SQLite Tabanlı Bilgi Grafı (GraphRAG Prensipleri):
   - Harici karmaşık Neo4j veritabanı kurmadan, SQLite üzerinde belge-proje ve belge-belge ilişkilerini haritalar.
2. Otomatik İlişki ve Varlık Çözümleme:
   - Proje kodları (örn. `IZM-2024-101`), sözleşme numaraları (`SOZ-2024-55`), hakedişler ve personelleri bağlar.
   - Excel formülleri (`D29-D33`), tarihler (`2025-11-27`) ve OCR/bozuk-font gürültüsü (`ALLM-SAT1M`) gibi sahte kodları eler.
   - Yeniden çalıştırmalarda yinelenen kenar oluşumunu önleyecek şekilde idempotent çalışır.
3. Proje Ekosistemi Keşfi (`ProjectGraphNetwork`):
   - Bir proje koduna ait zemin etüt raporu, iksa sözleşmesi, hakediş ve bordroları tek bir ağ grafında toplar.
4. Çapraz Belge Tutarsızlık Denetimi (`DiscrepancyReport`):
   - Tarih tutarsızlıkları (ISO `YYYY-MM-DD` ve Türkçe `DD.MM.YYYY` / `DD/MM/YYYY` tarih ayrıştırmalı)
   - Teknik parametre uyuşmazlıkları (örn. sözleşmede 80 cm fore kazık, raporda 65 cm)
   - Tutar/bedel tutarsızlıkları (örn. hakediş/fatura toplamının sözleşme tavanını aşması)
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Optional

from models.catalog_model import CatalogModel, normalize_turkish
from models.schemas import (
    DiscrepancyReport,
    DocumentRelationRecord,
    ProjectGraphNetwork,
    RelationType,
)

# Geçerli proje/sözleşme/deney kodu kalıbı:
# - Yalnızca büyük harfli saf alfabetik ön ek (2-8 harf: IZM, ABC, SOZ, SPT, TEK...)
# - Ardından en az bir sayısal veya harf+rakam segmenti (-2024, -101, -N30, -B2)
# - Excel hücre referansları (D29-D33), tarihler (2025-11-27), kelime ikilileri (ALT-ARA)
#   ve harf arasına rakam karışmış OCR hataları (ALLM-SAT1M) dışlanır.
_STRICT_CODE_RE = re.compile(r"\b([A-Z]{2,8}(?:-(?:\d{1,6}|[A-Z]{1,2}\d{1,4}))+)\b")
_NON_PROJECT_PREFIXES = {"MADDE", "SAYFA", "BOLUM", "TABLO", "SEKIL", "FIKRA", "BENT"}


class RelationService:
    """Faz 7 — Belgeler Arası İlişkisel Zekâ ve Çapraz Tutarsızlık Motoru."""

    def __init__(self, catalog: CatalogModel) -> None:
        self.catalog = catalog

    @staticmethod
    def extract_project_codes(text: str) -> list[str]:
        """Metinden gerçek proje/sözleşme/teknik kodları temiz şekilde çıkarır."""
        if not text:
            return []
        codes: list[str] = []
        seen: set[str] = set()
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("="):
                continue
            for m in _STRICT_CODE_RE.findall(line):
                prefix = m.split("-", 1)[0]
                if prefix in _NON_PROJECT_PREFIXES:
                    continue
                if m not in seen:
                    seen.add(m)
                    codes.append(m)
        return codes

    @staticmethod
    def _parse_date(raw: str) -> Optional[date]:
        if not raw:
            return None
        s = raw.strip()
        m_iso = re.search(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b", s)
        if m_iso:
            try:
                return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
            except ValueError:
                pass
        m_tr = re.search(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", s)
        if m_tr:
            try:
                return date(int(m_tr.group(3)), int(m_tr.group(2)), int(m_tr.group(1)))
            except ValueError:
                pass
        return None

    @staticmethod
    def _parse_currency_amount(raw: str) -> tuple[Optional[float], Optional[str]]:
        if not raw:
            return None, None
        upper = raw.upper()
        unit = None
        if "TL" in upper or "₺" in raw or "TRY" in upper:
            unit = "TL"
        elif "$" in raw or "USD" in upper:
            unit = "USD"
        elif "€" in raw or "EUR" in upper:
            unit = "EUR"
        else:
            return None, None

        clean = re.sub(r"[^\d,\.]", "", raw)
        if not clean:
            return None, unit
        if "," in clean and "." in clean:
            if clean.rfind(",") > clean.rfind("."):
                clean = clean.replace(".", "").replace(",", ".")
            else:
                clean = clean.replace(",", "")
        elif "." in clean:
            parts = clean.split(".")
            if len(parts) > 2:
                if all(len(p) == 3 and p.isdigit() for p in parts[1:]):
                    clean = clean.replace(".", "")
                else:
                    return None, unit
            elif len(parts) == 2 and len(parts[1]) == 3:
                clean = clean.replace(".", "")
        elif "," in clean:
            parts = clean.split(",")
            if len(parts) == 2 and len(parts[1]) == 3:
                clean = clean.replace(",", "")
            else:
                clean = clean.replace(",", ".")
        try:
            return float(clean), unit
        except ValueError:
            return None, unit

    def extract_and_link_relations(self, doc_id: int) -> list[DocumentRelationRecord]:
        """Bir belgenin profil, bölüm ve metinlerinden ilişkileri idempotent çıkarır ve kaydeder."""
        doc_meta = self.catalog.get_document_by_id(doc_id)
        if not doc_meta or doc_meta.get("is_deleted"):
            return []

        discovered: list[DocumentRelationRecord] = []
        codes_found: list[str] = []
        seen_codes: set[str] = set()

        def _add_code(code: str) -> None:
            up = code.strip().upper()
            if up and up not in seen_codes:
                seen_codes.add(up)
                codes_found.append(up)

        # 1. Seviye 1 Belge Profilinden Proje Kodlarını ve Varlıkları Al
        profiles = self.catalog.get_all_document_profiles()
        doc_prof = next((p for p in profiles if p.doc_id == doc_id), None)
        if doc_prof:
            for c in doc_prof.related_project_codes:
                _add_code(c)
            seen_entities: set[str] = set()
            for entity in doc_prof.key_entities:
                clean_ent = " ".join(entity.split()).strip()
                norm_ent = normalize_turkish(clean_ent)
                if len(clean_ent) >= 3 and norm_ent not in seen_entities:
                    seen_entities.add(norm_ent)
                    discovered.append(
                        DocumentRelationRecord(
                            source_doc_id=doc_id,
                            relation_type=RelationType.ISSUED_BY,
                            relation_key=clean_ent,
                            confidence=0.9,
                            evidence_quote=f"Belge varlığı: {clean_ent}",
                        )
                    )

        # 2. Yayımlanmış parçalar üzerinden geçerli Proje/Sözleşme Kodlarını Çek
        searchable_ver = (
            self.catalog.get_searchable_document_version(doc_id)
            if hasattr(self.catalog, "get_searchable_document_version")
            else self.catalog.get_active_document_version(doc_id)
        )
        chunks = (
            self.catalog._conn.execute(
                "SELECT text FROM chunks WHERE doc_id = ? AND version_id = ?",
                (doc_id, int(searchable_ver["id"])),
            ).fetchall()
            if searchable_ver
            else []
        )
        for ch in chunks:
            for code in self.extract_project_codes(ch["text"]):
                _add_code(code)

        # Önceki giden ilişkileri temizleyip yeniden kur (yinelenen kenar önleme)
        self.catalog.clear_outgoing_relations(doc_id)

        # 3. Her Proje Kodu için BELONGS_TO_PROJECT ve çapraz DEPENDS_ON kur
        for p_code in codes_found:
            discovered.append(
                DocumentRelationRecord(
                    source_doc_id=doc_id,
                    relation_type=RelationType.BELONGS_TO_PROJECT,
                    relation_key=p_code,
                    confidence=1.0,
                    evidence_quote=f"Proje kodu: {p_code}",
                )
            )

            existing_rels = self.catalog.get_relations_by_project_code(p_code)
            seen_targets: set[int] = set()
            for ex in existing_rels:
                other_doc_id = int(ex["source_doc_id"])
                if other_doc_id != doc_id and other_doc_id not in seen_targets:
                    seen_targets.add(other_doc_id)
                    discovered.append(
                        DocumentRelationRecord(
                            source_doc_id=doc_id,
                            target_doc_id=other_doc_id,
                            relation_type=RelationType.DEPENDS_ON,
                            relation_key=p_code,
                            confidence=0.95,
                            evidence_quote=f"{p_code} projesine ortak bağımlılık",
                        )
                    )

        # Yinelenen (target_doc_id, relation_type, relation_key) kayıtlarını ele ve kaydet
        saved_records: list[DocumentRelationRecord] = []
        seen_edges: set[tuple[Optional[int], str, str]] = set()
        for r in discovered:
            edge_key = (r.target_doc_id, r.relation_type.value, r.relation_key.upper())
            if edge_key in seen_edges:
                continue
            seen_edges.add(edge_key)
            rid = self.catalog.save_document_relation(r)
            r.id = rid
            saved_records.append(r)

        return saved_records

    def link_all_documents(self) -> dict[str, Any]:
        """Katalogdaki tüm aktif indekslenmiş belgeler için ilişkileri idempotent olarak çıkarır."""
        docs = [
            d for d in self.catalog.get_all_documents()
            if d.get("is_indexed") == 1
        ]
        total_relations = 0
        project_codes: set[str] = set()
        for d in docs:
            rels = self.extract_and_link_relations(int(d["id"]))
            total_relations += len(rels)
            for r in rels:
                if r.relation_type == RelationType.BELONGS_TO_PROJECT:
                    project_codes.add(r.relation_key)
        return {
            "documents_linked": len(docs),
            "total_relations": total_relations,
            "project_codes": sorted(project_codes),
        }

    def find_documents_by_entity(self, entity_query: str) -> list[dict[str, Any]]:
        """Bir kişi, kurum veya kavram varlığının geçtiği belgeleri graf ve profillerden bulur."""
        norm_q = normalize_turkish(entity_query).strip()
        if len(norm_q) < 2:
            return []

        matched_by_doc: dict[int, dict[str, Any]] = {}

        # 1. document_relations üzerinden ara
        for rel in self.catalog.get_all_relations():
            rel_key = str(rel.get("relation_key") or "")
            norm_key = normalize_turkish(rel_key)
            if norm_q in norm_key or norm_key in norm_q:
                did = int(rel["source_doc_id"])
                d = self.catalog.get_document_by_id(did)
                if d and not d.get("is_deleted"):
                    entry = matched_by_doc.setdefault(did, {
                        "doc_id": did,
                        "file_name": d["file_name"],
                        "file_path": d["file_path"],
                        "category": d["category"],
                        "matched_keys": [],
                        "relation_types": [],
                    })
                    if rel_key not in entry["matched_keys"]:
                        entry["matched_keys"].append(rel_key)
                    if rel["relation_type"] not in entry["relation_types"]:
                        entry["relation_types"].append(rel["relation_type"])

        # 2. document_profiles varlıklarından (henüz linklenmemiş olsa bile) tamamla
        for prof in self.catalog.get_all_document_profiles():
            for ent in list(prof.key_entities) + list(prof.related_project_codes):
                norm_ent = normalize_turkish(ent)
                if norm_q in norm_ent or (len(norm_ent) >= 3 and norm_ent in norm_q):
                    d = self.catalog.get_document_by_id(prof.doc_id)
                    if d and not d.get("is_deleted"):
                        entry = matched_by_doc.setdefault(prof.doc_id, {
                            "doc_id": prof.doc_id,
                            "file_name": d["file_name"],
                            "file_path": d["file_path"],
                            "category": d["category"],
                            "matched_keys": [],
                            "relation_types": [],
                        })
                        if ent not in entry["matched_keys"]:
                            entry["matched_keys"].append(ent)

        return list(matched_by_doc.values())

    def get_project_ecosystem(self, project_code: str) -> ProjectGraphNetwork:
        """Bir projeye ait tüm ilişkili belgeleri, varlıkları ve bağlantıları döner."""
        clean_code = project_code.strip().upper()
        raw_relations = self.catalog.get_relations_by_project_code(clean_code)

        doc_ids: list[int] = []
        seen_doc_ids: set[int] = set()
        for r in raw_relations:
            for col in ("source_doc_id", "target_doc_id"):
                if r.get(col) is not None:
                    did = int(r[col])
                    if did not in seen_doc_ids:
                        seen_doc_ids.add(did)
                        doc_ids.append(did)

        documents: list[dict[str, Any]] = []
        for did in doc_ids:
            d = self.catalog.get_document_by_id(did)
            if d and not d.get("is_deleted"):
                documents.append({
                    "doc_id": did,
                    "file_name": d["file_name"],
                    "category": d["category"],
                    "file_path": d["file_path"],
                })

        # Varlıkları tekilleştirerek topla
        entities: list[dict[str, Any]] = []
        seen_entities: set[tuple[str, str, int]] = set()
        for did in doc_ids:
            all_rels = self.catalog.get_relations_for_doc(did)
            for rel in all_rels:
                if rel["relation_type"] in (RelationType.ISSUED_BY.value, RelationType.SUPERVISED_BY.value):
                    ek = (str(rel["relation_key"]), str(rel["relation_type"]), did)
                    if ek not in seen_entities:
                        seen_entities.add(ek)
                        entities.append({
                            "name": rel["relation_key"],
                            "type": rel["relation_type"],
                            "doc_id": did,
                        })

        discrepancies = self.detect_cross_document_discrepancies(clean_code)

        return ProjectGraphNetwork(
            project_code=clean_code,
            total_documents=len(documents),
            documents=documents,
            entities=entities,
            relations=raw_relations,
            discrepancies=discrepancies,
        )

    def detect_cross_document_discrepancies(self, project_code: str) -> list[DiscrepancyReport]:
        """Aynı proje koduna bağlı belgeler arasındaki tarih, çap ve tutar çelişkilerini tespit eder."""
        clean_code = project_code.strip().upper()
        raw_relations = self.catalog.get_relations_by_project_code(clean_code)

        doc_ids = sorted({int(r["source_doc_id"]) for r in raw_relations})
        if len(doc_ids) < 2:
            return []

        discrepancies: list[DiscrepancyReport] = []

        all_doc_profs = {p.doc_id: p for p in self.catalog.get_all_document_profiles() if p.doc_id in doc_ids}
        all_sec_cards = [c for c in self.catalog.get_all_section_profiles() if c.doc_id in doc_ids]

        # 1. Teknik Parametre Çelişkisi: Fore Kazık Çapı Denetimi
        pile_diameters: dict[int, tuple[str, str]] = {}
        for card in all_sec_cards:
            full_sec = f"{card.summary} {' '.join(card.key_concepts)} {' '.join(card.key_amounts)}"
            match = re.search(r"(\d{2,3})\s*cm\s*(?:çaplı|çap)", full_sec, re.IGNORECASE)
            if match:
                d_meta = self.catalog.get_document_by_id(card.doc_id)
                f_name = d_meta["file_name"] if d_meta else f"Belge_{card.doc_id}"
                pile_diameters.setdefault(card.doc_id, (f_name, match.group(1)))

        if len(pile_diameters) >= 2:
            docs = list(pile_diameters.items())
            for i in range(len(docs)):
                for j in range(i + 1, len(docs)):
                    _, (f1_name, d1_val) = docs[i]
                    _, (f2_name, d2_val) = docs[j]
                    if d1_val != d2_val:
                        discrepancies.append(
                            DiscrepancyReport(
                                issue_type="PARAMETER_MISMATCH",
                                source_doc_name=f1_name,
                                target_doc_name=f2_name,
                                field_name="fore_kazik_capi",
                                source_value=f"{d1_val} cm",
                                target_value=f"{d2_val} cm",
                                detail=(
                                    f"Teknik parametre uyumsuzluğu: `{f1_name}` belgesinde kazık çapı {d1_val} cm "
                                    f"belirtilmişken, `{f2_name}` belgesinde {d2_val} cm olarak geçmektedir."
                                ),
                                severity="CRITICAL",
                            )
                        )

        # 2. Tarih Tutarsızlığı: Sözleşme Tarihi vs Hakediş/İlerleme Tarihi
        doc_dates: dict[int, tuple[str, str, str, date]] = {}
        for card in all_sec_cards:
            for raw_dt in card.key_dates:
                parsed_dt = self._parse_date(raw_dt)
                if parsed_dt is None:
                    continue
                d_meta = self.catalog.get_document_by_id(card.doc_id)
                f_name = d_meta["file_name"] if d_meta else f"Belge_{card.doc_id}"
                p = all_doc_profs.get(card.doc_id)
                d_type = p.document_type if p else "Belge"
                existing = doc_dates.get(card.doc_id)
                if existing is None or parsed_dt < existing[3]:
                    doc_dates[card.doc_id] = (f_name, d_type, raw_dt, parsed_dt)

        date_entries = list(doc_dates.items())
        for i in range(len(date_entries)):
            for j in range(len(date_entries)):
                if i == j:
                    continue
                _, (f_contract, t_contract, raw_contract, dt_contract) = date_entries[i]
                _, (f_progress, t_progress, raw_progress, dt_progress) = date_entries[j]

                norm_t1 = normalize_turkish(t_contract)
                norm_t2 = normalize_turkish(t_progress)

                if "sozlesme" in norm_t1 and ("hakedis" in norm_t2 or "ilerleme" in norm_t2):
                    if dt_progress < dt_contract:
                        discrepancies.append(
                            DiscrepancyReport(
                                issue_type="DATE_INCONSISTENCY",
                                source_doc_name=f_contract,
                                target_doc_name=f_progress,
                                field_name="belge_tarihi",
                                source_value=raw_contract,
                                target_value=raw_progress,
                                detail=f"Kronolojik hata: Hakediş/rapor tarihi ({raw_progress}), sözleşme imza tarihinden ({raw_contract}) öncedir.",
                                severity="CRITICAL",
                            )
                        )

        # 3. Tutar/Bedel Tutarsızlığı: Hakediş/Fatura Toplamının Sözleşme Tavanını Aşması
        doc_amounts: dict[int, tuple[str, str, float, str, str]] = {}
        for card in all_sec_cards:
            d_meta = self.catalog.get_document_by_id(card.doc_id)
            f_name = d_meta["file_name"] if d_meta else f"Belge_{card.doc_id}"
            p = all_doc_profs.get(card.doc_id)
            d_type = p.document_type if p else "Belge"
            for raw_amt in card.key_amounts:
                val, unit = self._parse_currency_amount(raw_amt)
                if val is None or unit is None:
                    continue
                existing = doc_amounts.get(card.doc_id)
                if existing is None or val > existing[2]:
                    doc_amounts[card.doc_id] = (f_name, d_type, val, unit, raw_amt)

        amt_entries = list(doc_amounts.items())
        for i in range(len(amt_entries)):
            for j in range(len(amt_entries)):
                if i == j:
                    continue
                _, (f_contract, t_contract, v_contract, u_contract, raw_contract_amt) = amt_entries[i]
                _, (f_claim, t_claim, v_claim, u_claim, raw_claim_amt) = amt_entries[j]

                norm_t1 = normalize_turkish(t_contract)
                norm_t2 = normalize_turkish(t_claim)

                if "sozlesme" in norm_t1 and ("hakedis" in norm_t2 or "fatura" in norm_t2):
                    if u_contract == u_claim and v_claim > v_contract:
                        discrepancies.append(
                            DiscrepancyReport(
                                issue_type="AMOUNT_MISMATCH",
                                source_doc_name=f_contract,
                                target_doc_name=f_claim,
                                field_name="sozlesme_bedeli",
                                source_value=raw_contract_amt,
                                target_value=raw_claim_amt,
                                detail=(
                                    f"Bütçe aşımı: `{f_claim}` belgesindeki tutar ({raw_claim_amt}), "
                                    f"`{f_contract}` sözleşme tavanını ({raw_contract_amt}) aşmaktadır."
                                ),
                                severity="CRITICAL",
                            )
                        )

        return discrepancies
