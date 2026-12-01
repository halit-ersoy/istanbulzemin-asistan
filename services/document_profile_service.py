"""İstanbulzemin AI — Faz 2 Hiyerarşik Belge Profili ve RAPTOR Modeli Servisi.

Görevleri:
- Seviye 1: Belge Anlam Kartı (`DocumentProfileCard`)
- Seviye 2: Bölüm Anlam Kartları (`SectionProfileCard`)
- Seviye 3: Orijinal İçerik (`ExtractedChunk`, `ExtractedCell`, `ExtractedFactRecord`)
- Kaynak İzlenebilirlik Zinciri (`SourceTraceabilityChain`): Anlam kartından dosya, sayfa ve chunk'a geri dönüş.
"""

from __future__ import annotations

import inspect
import re
from typing import Any, Callable, Optional

from models.catalog_model import CatalogModel
from models.ollama_model import OperationPausedError
from models.schemas import (
    DocumentProfileCard,
    DocumentSection,
    ExtractedCell,
    ExtractedChunk,
    ExtractedFactRecord,
    FactType,
    JobStatus,
    JobType,
    ProcessingJobRecord,
    SectionProfileCard,
    SourceTraceabilityChain,
)


RE_AMOUNT = re.compile(r"\b\d+(?:[.,]\d+)*\s*(?:TL|USD|EUR|TRY)\b", re.IGNORECASE)
RE_DATE_DURATION = re.compile(r"(\b\d{1,4}\s*takvim\s*günü\b|\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b|\b202[4-9]\b)", re.IGNORECASE)
RE_PROJECT_CODE = re.compile(r"\b(IZM-\d{4}-\d{3})\b")
RE_SPT = re.compile(r"\b(SPT-?N?30?\s*=?\s*\d+)\b", re.IGNORECASE)
RE_PILE_DIAMETER = re.compile(r"(Ø\s*\d+\s*cm|\b\d+\s*cm\s*çap\w*)", re.IGNORECASE)
RE_CONCRETE = re.compile(r"\b(C\d{2}/\d{2})\b")
RE_STEEL = re.compile(r"\b(B\d{3}[A-C]?)\b")


class DocumentProfileService:
    """Faz 2 Hiyerarşik Veri Modeli Yöneticisi."""

    def __init__(self, catalog: CatalogModel, ollama: Optional[Any] = None) -> None:
        self.catalog = catalog
        self.ollama = ollama

    @staticmethod
    def _accepts_kwarg(fn: Any, kw: str) -> bool:
        try:
            sig = inspect.signature(fn)
            return kw in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
        except (TypeError, ValueError):
            return False

    @staticmethod
    def format_section_card_text(card: SectionProfileCard) -> str:
        return (
            f"{card.section_title} {card.section_path} {card.summary} "
            f"{' '.join(card.key_concepts)} {' '.join(card.key_amounts)} {' '.join(card.key_dates)}"
        ).strip()

    @staticmethod
    def format_document_card_text(card: DocumentProfileCard) -> str:
        return (
            f"{card.subject} {card.purpose} {card.scope} {card.overall_summary} "
            f"{' '.join(card.key_entities)} {' '.join(card.related_project_codes)}"
        ).strip()

    def prepare_hierarchy_payload(
        self,
        file_name: str,
        category: str,
        sections: list[DocumentSection],
        use_remote_embeddings: bool = True,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """Faz 009: Bölüm/belge özetleri ile Ollama gömmelerini SQLite kilidi dışında önceden hazırlar."""
        if cancel_check is not None and cancel_check():
            raise OperationPausedError("Hiyerarşik profil hazırlığı duraklatıldı.")
        if not sections:
            return {
                "section_cards_meta": [],
                "sec_embeddings": [],
                "sec_emb_model": None,
                "doc_emb": None,
                "doc_emb_model": None,
            }

        sec_meta: list[dict[str, Any]] = []
        sec_texts: list[str] = []
        sec_titles: list[str] = []
        for sec in sections:
            if cancel_check is not None and cancel_check():
                raise OperationPausedError("Hiyerarşik profil hazırlığı duraklatıldı.")
            summary = self._generate_section_summary(sec)
            concepts = self._extract_key_concepts(sec.content)
            amounts = RE_AMOUNT.findall(sec.content)
            dates = RE_DATE_DURATION.findall(sec.content)
            sec_meta.append(
                {
                    "summary": summary,
                    "concepts": concepts,
                    "amounts": amounts,
                    "dates": dates,
                }
            )
            sec_texts.append(
                f"{sec.title} {sec.section_path} {summary} "
                f"{' '.join(concepts)} {' '.join(amounts)} {' '.join(dates)}".strip()[:1500]
            )
            sec_titles.append(f"{file_name} - {sec.title or sec.section_path}".strip(" -"))

        is_eg2 = bool(
            self.ollama is not None
            and hasattr(self.ollama, "is_embeddinggemma2_model")
            and self.ollama.is_embeddinggemma2_model(getattr(self.ollama, "embedding_model", ""))
        )
        sec_embeddings: list[Optional[list[float]]] = [None] * len(sections)
        sec_emb_model: Optional[str] = None
        if self.ollama is not None and sec_texts:
            if cancel_check is not None and cancel_check():
                raise OperationPausedError("Bölüm vektörleme işlemi duraklatıldı.")
            emb_kwargs: dict[str, Any] = {"use_remote_if_available": use_remote_embeddings}
            if is_eg2:
                emb_kwargs["input_role"] = "document"
                emb_kwargs["titles"] = sec_titles
            if cancel_check is not None and self._accepts_kwarg(self.ollama.embed_texts, "cancel_check"):
                emb_kwargs["cancel_check"] = cancel_check
            vecs, sec_emb_model = self.ollama.embed_texts(sec_texts, **emb_kwargs)
            if cancel_check is not None and cancel_check():
                raise OperationPausedError("Bölüm vektörleme işlemi duraklatıldı.")
            sec_embeddings = list(vecs)

        doc_card_preview = self._generate_document_profile(
            doc_id=0,
            doc={"file_name": file_name, "category": category},
            version_id=0,
            index_version_id=0,
            sections=sections,
            section_profile_ids=[0] * len(sections),
            section_map=[],
        )
        doc_emb: Optional[list[float]] = None
        doc_emb_model: Optional[str] = None
        if self.ollama is not None:
            if cancel_check is not None and cancel_check():
                raise OperationPausedError("Belge profili vektörleme işlemi duraklatıldı.")
            doc_card_text = self.format_document_card_text(doc_card_preview)[:2000]
            doc_kwargs: dict[str, Any] = {"use_remote_if_available": use_remote_embeddings}
            if is_eg2:
                doc_kwargs["input_role"] = "document"
                doc_kwargs["title"] = str(file_name)
            if cancel_check is not None and self._accepts_kwarg(self.ollama.embed_text, "cancel_check"):
                doc_kwargs["cancel_check"] = cancel_check
            doc_emb = self.ollama.embed_text(doc_card_text, **doc_kwargs)
            if cancel_check is not None and cancel_check():
                raise OperationPausedError("Belge profili vektörleme işlemi duraklatıldı.")
            doc_emb_model = getattr(self.ollama, "last_embed_model_used", None) or sec_emb_model

        return {
            "section_cards_meta": sec_meta,
            "sec_embeddings": sec_embeddings,
            "sec_emb_model": sec_emb_model,
            "doc_emb": doc_emb,
            "doc_emb_model": doc_emb_model,
        }

    def build_and_save_hierarchy(
        self,
        doc_id: int,
        sections: list[DocumentSection],
        chunks: list[ExtractedChunk],
        cells: list[ExtractedCell],
        use_remote_embeddings: bool = True,
        version_id: Optional[int] = None,
        precomputed: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Bir belgenin 3 seviyeli hiyerarşisini (Belge Kartı, Bölüm Kartları, Olgular) kurup kaydeder."""
        doc = self.catalog.get_document_by_id(doc_id)
        if not doc:
            raise ValueError(f"Belge bulunamadı: {doc_id}")

        if version_id is None:
            version_info = self.catalog.get_active_document_version(doc_id)
            version_id = int(version_info["id"]) if version_info else 1
        else:
            version_id = int(version_id)
        index_version_id = (
            self.catalog.get_current_index_version_id()
            if hasattr(self.catalog, "get_current_index_version_id")
            else self.catalog.ensure_default_index_version()
        )

        db_sections = self.catalog.get_sections_by_doc_id(doc_id, version_id=version_id)
        sec_id_to_db_id = {s["section_id"]: s["id"] for s in db_sections}

        db_chunks_by_sec: dict[str, list[dict[str, Any]]] = {}
        chunk_rows = self.catalog._conn.execute(
            """
            SELECT id, section_id, char_start, char_end, text
            FROM chunks
            WHERE doc_id = ? AND version_id = ?
            ORDER BY chunk_index
            """,
            (doc_id, version_id),
        ).fetchall()
        for row in chunk_rows:
            if row["section_id"]:
                db_chunks_by_sec.setdefault(row["section_id"], []).append(dict(row))

        # 1. Seviye 2: Bölüm Anlam Kartları (SectionProfileCard)
        section_cards_data: list[tuple[DocumentSection, int, list[int], SectionProfileCard]] = []
        pre_meta = (precomputed or {}).get("section_cards_meta") if isinstance(precomputed, dict) else None

        for idx, sec in enumerate(sections):
            db_sec_id = sec_id_to_db_id.get(sec.section_id, 0)
            if isinstance(pre_meta, list) and idx < len(pre_meta):
                meta_item = pre_meta[idx]
                summary = meta_item["summary"]
                concepts = meta_item["concepts"]
                amounts = meta_item["amounts"]
                dates = meta_item["dates"]
            else:
                summary = self._generate_section_summary(sec)
                concepts = self._extract_key_concepts(sec.content)
                amounts = RE_AMOUNT.findall(sec.content)
                dates = RE_DATE_DURATION.findall(sec.content)

            db_chunk_rows = db_chunks_by_sec.get(sec.section_id, [])
            c_ids = [r["id"] for r in db_chunk_rows]

            sec_card = SectionProfileCard(
                doc_id=doc_id,
                version_id=version_id,
                index_version_id=index_version_id,
                section_db_id=db_sec_id,
                section_id=sec.section_id,
                section_title=sec.title,
                section_path=sec.section_path,
                page_start=sec.page_start,
                page_end=sec.page_end,
                char_start=sec.char_start,
                char_end=sec.char_end,
                summary=summary,
                key_concepts=concepts,
                key_amounts=amounts,
                key_dates=dates,
                exceptions_and_notes=[],
                source_chunk_ids=c_ids,
            )
            section_cards_data.append((sec, db_sec_id, c_ids, sec_card))

        is_eg2 = bool(
            self.ollama is not None
            and hasattr(self.ollama, "is_embeddinggemma2_model")
            and self.ollama.is_embeddinggemma2_model(getattr(self.ollama, "embedding_model", ""))
        )
        if isinstance(precomputed, dict) and "sec_embeddings" in precomputed:
            sec_embeddings = list(precomputed.get("sec_embeddings") or [])
            if len(sec_embeddings) < len(section_cards_data):
                sec_embeddings.extend([None] * (len(section_cards_data) - len(sec_embeddings)))
            sec_emb_model = precomputed.get("sec_emb_model")
        else:
            sec_embeddings = [None] * len(section_cards_data)
            sec_emb_model = None
            if self.ollama is not None and section_cards_data:
                sec_texts = [self.format_section_card_text(item[3])[:1500] for item in section_cards_data]
                if is_eg2:
                    sec_titles = [
                        f"{doc['file_name']} - {item[3].section_title or item[3].section_path}".strip(" -")
                        for item in section_cards_data
                    ]
                    vecs, sec_emb_model = self.ollama.embed_texts(
                        sec_texts,
                        use_remote_if_available=use_remote_embeddings,
                        input_role="document",
                        titles=sec_titles,
                    )
                else:
                    vecs, sec_emb_model = self.ollama.embed_texts(
                        sec_texts, use_remote_if_available=use_remote_embeddings
                    )
                sec_embeddings = list(vecs)

        section_profile_ids: list[int] = []
        section_map: list[dict[str, Any]] = []

        for idx, (sec, db_sec_id, c_ids, sec_card) in enumerate(section_cards_data):
            sp_id = self.catalog.save_section_profile(
                sec_card,
                embedding=sec_embeddings[idx],
                embedding_model=sec_emb_model,
            )
            section_profile_ids.append(sp_id)

            section_map.append({
                "section_id": sec.section_id,
                "title": sec.title,
                "level": sec.level,
                "section_path": sec.section_path,
                "profile_id": sp_id,
            })

            # extracted_facts tespiti ve kaydı
            self._extract_and_save_facts(
                doc_id, version_id, db_sec_id, c_ids, sec,
                source_chunks=db_chunks_by_sec.get(sec.section_id),
            )

            # processing_jobs kaydı
            job = ProcessingJobRecord(
                doc_id=doc_id,
                version_id=version_id,
                index_version_id=index_version_id,
                section_db_id=db_sec_id,
                job_type=JobType.SECTION_PROFILE,
                status=JobStatus.PENDING,
            )
            self.catalog.enqueue_processing_job(job)

        # 2. Seviye 1: Belge Anlam Kartı (DocumentProfileCard)
        doc_card = self._generate_document_profile(
            doc_id=doc_id,
            doc=doc,
            version_id=version_id,
            index_version_id=index_version_id,
            sections=sections,
            section_profile_ids=section_profile_ids,
            section_map=section_map,
        )
        if isinstance(precomputed, dict) and "doc_emb" in precomputed:
            doc_emb = precomputed.get("doc_emb")
            doc_emb_model = precomputed.get("doc_emb_model") or sec_emb_model
        else:
            doc_emb = None
            doc_emb_model = None
            if self.ollama is not None:
                doc_card_text = self.format_document_card_text(doc_card)[:2000]
                if is_eg2:
                    doc_emb = self.ollama.embed_text(
                        doc_card_text,
                        use_remote_if_available=use_remote_embeddings,
                        input_role="document",
                        title=str(doc["file_name"]),
                    )
                else:
                    doc_emb = self.ollama.embed_text(
                        doc_card_text,
                        use_remote_if_available=use_remote_embeddings,
                    )
                doc_emb_model = getattr(self.ollama, "last_embed_model_used", None) or sec_emb_model
        doc_profile_id = self.catalog.save_document_profile(
            doc_card,
            embedding=doc_emb,
            embedding_model=doc_emb_model,
        )

        doc_job = ProcessingJobRecord(
            doc_id=doc_id,
            version_id=version_id,
            index_version_id=index_version_id,
            section_db_id=None,
            job_type=JobType.DOCUMENT_PROFILE,
            status=JobStatus.PENDING,
        )
        self.catalog.enqueue_processing_job(doc_job)

        return {
            "doc_id": doc_id,
            "document_profile_id": doc_profile_id,
            "section_profile_count": len(section_profile_ids),
            "section_profile_ids": section_profile_ids,
        }

    def _generate_section_summary(self, sec: DocumentSection) -> str:
        lines = [l.strip() for l in sec.content.splitlines() if l.strip()]
        if not lines:
            return f"{sec.title} bölümü başlık kaydı."
        first_few = " ".join(lines[:2])
        if len(first_few) > 220:
            first_few = first_few[:220] + "..."
        return f"{sec.title}: {first_few}"

    def _extract_key_concepts(self, text: str) -> list[str]:
        concepts: list[str] = []
        for pat, label in [
            (RE_PROJECT_CODE, "Proje Kodu"),
            (RE_SPT, "SPT Deneyi"),
            (RE_PILE_DIAMETER, "Kazık Çapı"),
            (RE_CONCRETE, "Beton Sınıfı"),
            (RE_STEEL, "Çelik Sınıfı"),
        ]:
            matches = pat.findall(text)
            if matches:
                concepts.extend([m.strip() for m in matches if m.strip() not in concepts])
        return concepts

    def _extract_and_save_facts(
        self,
        doc_id: int,
        version_id: int,
        section_db_id: int,
        chunk_ids: list[int],
        sec: DocumentSection,
        source_chunks: Optional[list[dict[str, Any]]] = None,
    ) -> None:
        if source_chunks is None:
            source_chunks = self.catalog.get_chunks_for_section(
                doc_id,
                sec.section_id,
                version_id=version_id,
            )
        for pattern, kind, key in ((RE_PROJECT_CODE, FactType.PROJECT_CODE, 'project_code'),
                                   (RE_AMOUNT, FactType.MONETARY_AMOUNT, 'monetary_amount')):
            for match in pattern.finditer(sec.content):
                quote = match.group(0)
                start, end = sec.char_start + match.start(), sec.char_start + match.end()
                chunk = next((c for c in source_chunks if c['char_start'] <= start
                              and c['char_end'] >= end and quote in c['text']), None)
                unit_match = re.search(r'\b(TL|USD|EUR|TRY)\b', quote, re.I)
                page = next((p['page'] for p in sec.page_spans
                             if p['start'] <= match.start() < p['end']), sec.page_start)
                self.catalog.save_extracted_fact(ExtractedFactRecord(
                    doc_id=doc_id, version_id=version_id, section_db_id=section_db_id,
                    chunk_id=chunk['id'] if chunk else None, fact_type=kind, fact_key=key,
                    fact_value=quote, unit=unit_match.group(1).upper() if unit_match else None,
                    page_number=page, char_start=start, char_end=end, evidence_quote=quote))

    def _generate_document_profile(
        self,
        doc_id: int,
        doc: dict[str, Any],
        version_id: int,
        index_version_id: int,
        sections: list[DocumentSection],
        section_profile_ids: list[int],
        section_map: list[dict[str, Any]],
    ) -> DocumentProfileCard:
        file_name = doc["file_name"]
        cat = doc["category"]
        combined_text = " ".join(s.content for s in sections)

        p_codes = list(set(RE_PROJECT_CODE.findall(f"{file_name} {combined_text}")))
        doc_type = "Sözleşme" if "sozlesme" in file_name.lower() else ("Rapor" if "rapor" in file_name.lower() else cat.title())

        subject = f"{p_codes[0] if p_codes else file_name} Belgesi"
        purpose = f"{doc_type} kapsamındaki hak, yükümlülük ve teknik şartların tanımı."
        scope = f"Toplam {len(sections)} bölüm ve {len(section_profile_ids)} anlam kartı."
        overall_summary = f"{file_name} adlı {doc_type} belgesi; {len(sections)} ana başlık altında analiz edilmiştir."

        return DocumentProfileCard(
            doc_id=doc_id,
            version_id=version_id,
            index_version_id=index_version_id,
            document_type=doc_type,
            subject=subject,
            purpose=purpose,
            scope=scope,
            overall_summary=overall_summary,
            key_entities=p_codes,
            related_project_codes=p_codes,
            section_map=section_map,
            section_profile_ids=section_profile_ids,
        )

    def trace(self, level: int, item_id: int, source_kind: Optional[str] = None) -> Optional[SourceTraceabilityChain]:
        """Tam kaynak izlenebilirlik zinciri: Karttan ham veriye geri dönüş."""
        if level == 1:
            return self.catalog.trace_from_document_profile(item_id)
        if level == 2:
            return self.catalog.trace_from_section_profile(item_id)
        if level == 3:
            if source_kind == "chunk":
                return self.catalog.trace_from_chunk(item_id)
            return self.catalog.trace_from_extracted_fact(item_id)
        return None
