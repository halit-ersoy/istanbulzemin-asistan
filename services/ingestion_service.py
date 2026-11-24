"""One local, transactional ingestion pipeline for disk and network sources."""
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
import json

from models.schemas import ArchiveInventoryReport, FileHealthStatus, ExtractionResult, ConfidentialityLevel
from models.filesystem_model import FilesystemModel
from models.ollama_model import OllamaModel
from services.document_structure_service import DocumentStructureService
from services.document_profile_service import DocumentProfileService

PIPELINE_VERSION = "phase012-source-v4"


class IngestionService:
    def __init__(self, catalog, security_policy, filesystem=None, structure=None,
                 ollama=None, build_profiles=True, structural=True, vector_store=None):
        self.catalog = catalog
        self.policy = security_policy
        self.filesystem = filesystem or FilesystemModel(security_policy)
        self.structure = structure or DocumentStructureService()
        self.ollama = ollama or OllamaModel()
        self.profiles = DocumentProfileService(catalog, ollama=self.ollama)
        self.build_profiles = build_profiles
        self.structural = structural
        self.vector_store = vector_store

    def _sync_doc_to_vector_store(
        self,
        doc_id: int,
        version_id: int,
        confidentiality: str,
        embedding_model_label: str,
    ) -> None:
        if not self.vector_store or not self.vector_store.enabled:
            return
        points = []
        chunk_rows = self.catalog._conn.execute(
            "SELECT id, section_id, page_number, embedding_json, embedding_model FROM chunks WHERE doc_id = ? AND version_id = ?",
            (doc_id, version_id),
        ).fetchall()
        for r in chunk_rows:
            if not r["embedding_json"]:
                continue
            mdl = r["embedding_model"] or embedding_model_label
            points.append({
                "level": 3,
                "record_id": int(r["id"]),
                "doc_id": doc_id,
                "version_id": version_id,
                "vector": json.loads(r["embedding_json"]),
                "embedding_model": mdl,
                "payload": {
                    "chunk_id": int(r["id"]),
                    "section_id": r["section_id"] or "",
                    "page_number": r["page_number"],
                    "confidentiality": confidentiality,
                    "analysis_state": "indexed",
                },
            })
        sec_rows = self.catalog._conn.execute(
            "SELECT id, section_id, page_start, analysis_state, embedding_json, embedding_model FROM section_profiles WHERE doc_id = ? AND version_id = ?",
            (doc_id, version_id),
        ).fetchall()
        for r in sec_rows:
            if not r["embedding_json"]:
                continue
            mdl = r["embedding_model"] or embedding_model_label
            points.append({
                "level": 2,
                "record_id": int(r["id"]),
                "doc_id": doc_id,
                "version_id": version_id,
                "vector": json.loads(r["embedding_json"]),
                "embedding_model": mdl,
                "payload": {
                    "section_id": r["section_id"] or "",
                    "page_number": r["page_start"],
                    "confidentiality": confidentiality,
                    "analysis_state": r["analysis_state"] or "draft",
                },
            })
        doc_rows = self.catalog._conn.execute(
            "SELECT id, analysis_state, embedding_json, embedding_model FROM document_profiles WHERE doc_id = ? AND version_id = ?",
            (doc_id, version_id),
        ).fetchall()
        for r in doc_rows:
            if not r["embedding_json"]:
                continue
            mdl = r["embedding_model"] or embedding_model_label
            points.append({
                "level": 1,
                "record_id": int(r["id"]),
                "doc_id": doc_id,
                "version_id": version_id,
                "vector": json.loads(r["embedding_json"]),
                "embedding_model": mdl,
                "payload": {
                    "confidentiality": confidentiality,
                    "analysis_state": r["analysis_state"] or "draft",
                },
            })
        if points:
            dimensions = {len(p["vector"]) for p in points}
            if len(dimensions) != 1:
                raise RuntimeError("Belgenin vektör boyutları tutarsız; yeniden vektör indeksleme gerekli.")
            current_dim = self.vector_store.collection_dim()
            if current_dim and current_dim not in dimensions and self.vector_store.total_points() > 0:
                raise RuntimeError("Vektör modeli/boyutu değişmiş; mevcut indeks korunuyor. Kontrollü yeniden vektör indeksleme gerekli.")
            written = self.vector_store.upsert_points(points)
            if written != len(points):
                raise RuntimeError(f"Vektör yazımı eksik: {written}/{len(points)}; yeniden tarama ile tekrar deneyin.")
        # Only remove obsolete versions after all replacements were acknowledged.
        self.vector_store.delete_obsolete_doc_versions(doc_id, version_id)

    def ingest_file(self, path, record=None, use_remote_embeddings: bool = True):
        path = Path(path).resolve()
        if not self.policy.is_path_allowed(path):
            raise PermissionError(f"İzin verilmeyen arşiv yolu: {path}")
        record = record or self.filesystem.inspect_file(path, deep_check=False)
        old = self.catalog._conn.execute("SELECT * FROM documents WHERE file_path=?", (str(path),)).fetchone()
        signature = PIPELINE_VERSION + (":structured" if self.structural else ":legacy")
        signature += f":{self.structure.pdf_backend}:{self.structure.max_chunk_chars}:{self.structure.chunk_overlap_chars}:profiles={self.build_profiles}"
        cached_extraction = None
        if old and record.sha256 and old['sha256'] == record.sha256:
            version = self.catalog.get_active_document_version(old['id'])
            extracted = self.catalog.get_extraction(version['id']) if version else None
            if (extracted and extracted['pipeline_version'] == signature
                    and not json.loads(extracted['extraction_json']).get('extraction_strategy', '').startswith('docling_failed')):
                record.health_status = FileHealthStatus(old['health_status'])
                record.status_detail = old['status_detail'] or ''
                record.page_or_sheet_count = old['page_or_sheet_count']
                record.confidentiality = ConfidentialityLevel(old['confidentiality'])
                stored_mdl_row = self.catalog._conn.execute(
                    "SELECT embedding_model FROM chunks WHERE doc_id = ? AND version_id = ? AND embedding_model IS NOT NULL LIMIT 1",
                    (old['id'], version['id']),
                ).fetchone()
                stored_mdl = stored_mdl_row["embedding_model"] if stored_mdl_row else "stored"
                self._sync_doc_to_vector_store(old['id'], version['id'], record.confidentiality.value, stored_mdl)
                return {'doc_id': old['id'], 'changed': False, 'record': record}
            if extracted and extracted['pipeline_version'] == signature.replace('phase012-source-v4','phase012-source-v3',1):
                from services.extraction_codec import decode_extraction
                candidate = decode_extraction(json.loads(extracted['extraction_json']))
                if not candidate.extraction_strategy.startswith('docling_failed'):
                    cached_extraction = candidate

        if old and record.health_status == FileHealthStatus.ACCESS_DENIED:
            raise OSError(record.status_detail or "Kaynağa erişilemiyor")
        terminal = {FileHealthStatus.ACCESS_DENIED, FileHealthStatus.EMPTY, FileHealthStatus.UNSUPPORTED}
        if (
            old
            and not old['is_deleted']
            and record.health_status in terminal
            and record.health_status != FileHealthStatus.ACCESS_DENIED
            and old['health_status'] == record.health_status.value
            and old['size_bytes'] == record.size_bytes
            and (old['modified_at'] or '') == (record.modified_at or '')
        ):
            return {'doc_id': old['id'], 'changed': False, 'record': record}
        if record.health_status in terminal:
            extraction = ExtractionResult(str(path), record.health_status, record.status_detail)
        else:
            extraction = cached_extraction or (self.structure.extract_structured(path) if self.structural
                          else self.filesystem.extractor.extract(path))
            # A source changing during extraction must never commit under the old hash.
            if self.filesystem.compute_sha256(path) != record.sha256:
                raise OSError(f"Dosya işleme sırasında değişti; yeniden denenmeli: {path.name}")
        if old and extraction.health_status in {FileHealthStatus.ACCESS_DENIED, FileHealthStatus.CORRUPTED, FileHealthStatus.ENCRYPTED}:
            raise OSError(extraction.status_detail or "Kaynak okunamadı")
        record.health_status = extraction.health_status
        record.status_detail = extraction.status_detail
        record.page_or_sheet_count = extraction.page_or_sheet_count
        record.confidentiality = self.policy.classify_confidentiality(path, extraction.full_text)
        if self.structural and extraction.sections:
            from services.source_validation import validate_extraction
            from services.extraction_codec import link_heading_only_sections
            link_heading_only_sections(extraction)
            validate_extraction(extraction)
        is_eg2 = bool(
            hasattr(self.ollama, "is_embeddinggemma2_model")
            and self.ollama.is_embeddinggemma2_model(getattr(self.ollama, "embedding_model", ""))
        )
        if is_eg2:
            doc_titles = [
                f"{record.name} - {c.section_title}".strip(" -") if c.section_title else record.name
                for c in extraction.chunks
            ]
            vectors, emb_model_used = self.ollama.embed_texts(
                [c.text for c in extraction.chunks],
                use_remote_if_available=use_remote_embeddings,
                input_role="document",
                titles=doc_titles,
            )
        else:
            vectors, emb_model_used = self.ollama.embed_texts(
                [c.text for c in extraction.chunks],
                use_remote_if_available=use_remote_embeddings,
            )
        live_digest = None
        if not str(emb_model_used or "").startswith("deterministic-hash-"):
            live_digest = getattr(self.ollama, "last_embed_model_digest", None)
            if not live_digest and hasattr(self.ollama, "get_live_embedding_digest"):
                live_digest = self.ollama.get_live_embedding_digest()
        recorded_cat_digest = (
            self.catalog.get_recorded_embedding_digest()
            if hasattr(self.catalog, "get_recorded_embedding_digest")
            else None
        )
        expected_opt_digest = (
            getattr(self.vector_store, "expected_model_digest", None)
            or getattr(self.ollama, "expected_model_digest", None)
        )
        if not str(emb_model_used or "").startswith("deterministic-hash-"):
            if expected_opt_digest and live_digest and str(expected_opt_digest).strip() != str(live_digest).strip():
                raise RuntimeError(
                    f"Model ağırlık özeti (digest) profil beklentisiyle uyuşmuyor: "
                    f"beklenen_profil_digest='{expected_opt_digest}', canlı_model_digest='{live_digest}'. Yazma durduruldu."
                )
            if recorded_cat_digest and live_digest and str(recorded_cat_digest).strip() != str(live_digest).strip():
                raise RuntimeError(
                    f"Model ağırlık özeti (digest) SQLite katalog kaydıyla uyuşmuyor: "
                    f"katalog_digest='{recorded_cat_digest}', canlı_model_digest='{live_digest}'. Yazma durduruldu."
                )
            if expected_opt_digest and recorded_cat_digest and str(expected_opt_digest).strip() != str(recorded_cat_digest).strip():
                raise RuntimeError(
                    f"Model ağırlık özeti (digest) profil ve SQLite katalog arasında uyuşmuyor: "
                    f"beklenen_profil_digest='{expected_opt_digest}', katalog_digest='{recorded_cat_digest}'. Yazma durduruldu."
                )
        if self.vector_store and self.vector_store.enabled and vectors:
            current_dim = self.vector_store.collection_dim()
            if current_dim and self.vector_store.total_points() > 0 and any(len(v) != current_dim for v in vectors):
                raise RuntimeError("Embedding boyutu mevcut indeksle uyuşmuyor; katalog sürümü korunuyor. Modeli kontrol edin.")
            self.vector_store.validate_model_compatibility(
                incoming_model=emb_model_used,
                vector_dim=len(vectors[0]),
                require_dense=is_eg2,
                allow_recreate=False,
                incoming_digest=live_digest,
                catalog_digest=recorded_cat_digest,
            )
        with self.catalog.atomic():
            doc_id = self.catalog.upsert_document(
                record,
                extraction.chunks,
                extraction.cells,
                vectors,
                extraction.sections,
                force_reindex=True,
                embedding_model=emb_model_used,
            )
            version = self.catalog.get_active_document_version(doc_id)
            self.catalog._conn.execute(
                'INSERT INTO source_extractions VALUES(?,?,?,?,?)',
                (version['id'], signature, extraction.full_text,
                 json.dumps(asdict(extraction), ensure_ascii=False), datetime.now(timezone.utc).isoformat()))
            if self.build_profiles and extraction.sections:
                self.profiles.build_and_save_hierarchy(
                    doc_id,
                    extraction.sections,
                    extraction.chunks,
                    extraction.cells,
                    use_remote_embeddings=use_remote_embeddings,
                )
            # A model outage halfway through card creation must not commit a
            # mixed-dimension version. Roll back the whole SQLite transaction.
            if self.vector_store and self.vector_store.enabled and vectors:
                import math
                expected_dim = len(vectors[0])
                for table in ("chunks", "section_profiles", "document_profiles"):
                    for row in self.catalog._conn.execute(
                        f"SELECT embedding_json, embedding_model FROM {table} WHERE doc_id=? AND version_id=?",
                        (doc_id, version['id']),
                    ).fetchall():
                        if row[0]:
                            vec = json.loads(row[0])
                            if len(vec) != expected_dim or not all(math.isfinite(float(v)) for v in vec):
                                raise RuntimeError("Belge vektörleri tutarsız; önceki katalog sürümü korundu.")
                        if row[1] and emb_model_used and not OllamaModel.embedding_models_match(row[1], emb_model_used):
                            raise RuntimeError("Belge vektörleri farklı modellerle karıştı; önceki katalog sürümü korundu.")
        self._sync_doc_to_vector_store(doc_id, version['id'], record.confidentiality.value, emb_model_used)
        return {'doc_id': doc_id, 'changed': True, 'record': record}

    def record_failure(self, path, detail):
        self.catalog._conn.execute(
            'INSERT INTO ingestion_events(file_path,status,detail,recorded_at) VALUES(?,?,?,?)',
            (str(path), 'failed', str(detail), datetime.now(timezone.utc).isoformat()))
        self.catalog._conn.commit()

    def scan(self, roots, progress_callback=None, use_remote_embeddings: bool = True):
        discovered = self.filesystem.scan_archive(roots, deep_check=False)
        report = ArchiveInventoryReport(discovered.root_paths, discovered.scanned_at)
        total = len(discovered.records)
        for idx, record in enumerate(discovered.records, start=1):
            try:
                if use_remote_embeddings:
                    result = self.ingest_file(record.path, record)
                else:
                    result = self.ingest_file(record.path, record, use_remote_embeddings=False)
                record = result['record']
            except PermissionError:
                raise
            except Exception as exc:
                record.health_status = FileHealthStatus.ACCESS_DENIED if isinstance(exc, OSError) else FileHealthStatus.CORRUPTED
                record.status_detail = f"İşlem tamamlanmadı; katalog ve vektör durumu yeniden kontrol edilmeli: {exc}"
                self.record_failure(record.path, record.status_detail)
            self.filesystem._accumulate_record(report, record)
            if progress_callback is not None:
                progress_callback(idx, total, record)
        return report
