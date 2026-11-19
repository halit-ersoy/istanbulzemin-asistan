"""İstanbulzemin AI — SQLite + FTS5 Katalog ve İndeks Veritabanı Modeli (Faz 0).

Faz 0 & Faz 2 uyumluluğu:
- Mevcut mimarideki `documents`, `chunks` (ve `chunks_fts`), `cells` tablolarını oluşturur.
- Okunamayan / bozuk / şifreli / boş belgeleri `health_status` ile kayıt altına alır,
  asla yanlışlıkla 'başarıyla indekslendi' (`is_indexed=1`) olarak işaretlemez.
- Türkçe karakter normalizasyonlu FTS5 aramasını destekler.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from models.schemas import (
    BaselineQualityReport,
    ConfidentialityLevel,
    DocumentProfileCard,
    DocumentRelationRecord,
    DocumentSection,
    DocumentVersionRecord,
    ExtractedCell,
    ExtractedChunk,
    ExtractedFactRecord,
    FactType,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    IndexVersionRecord,
    JobStatus,
    JobType,
    ProcessingJobRecord,
    SearchHit,
    SectionProfileCard,
    SourceTraceabilityChain,
)


TURKISH_CHAR_MAP = str.maketrans(
    "çğıöşüÇĞİÖŞÜâîûÂÎÛ",
    "cgiosuCGIOSUaiuAIU",
)


def normalize_turkish(text: str) -> str:
    """Arama tutarlılığı için Türkçe karakterleri ASCII karşılıklarıyla normalize eder."""
    return text.translate(TURKISH_CHAR_MAP).replace("\u0307", "").lower()


class CatalogCursor(sqlite3.Cursor):
    def execute(self, *args, **kwargs):
        with self.connection.operation_lock:
            return super().execute(*args, **kwargs)

    def executemany(self, *args, **kwargs):
        with self.connection.operation_lock:
            return super().executemany(*args, **kwargs)

    def executescript(self, *args, **kwargs):
        with self.connection.operation_lock:
            return super().executescript(*args, **kwargs)

    def fetchone(self):
        with self.connection.operation_lock:
            return super().fetchone()

    def fetchall(self):
        with self.connection.operation_lock:
            return super().fetchall()

    def __next__(self):
        with self.connection.operation_lock:
            return super().__next__()


class CatalogConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.atomic_depth = 0
        self.operation_lock = threading.RLock()

    def cursor(self, factory=CatalogCursor):
        return super().cursor(factory)

    def execute(self, *args, **kwargs):
        return self.cursor().execute(*args, **kwargs)

    def executemany(self, *args, **kwargs):
        return self.cursor().executemany(*args, **kwargs)

    def executescript(self, *args, **kwargs):
        return self.cursor().executescript(*args, **kwargs)

    def commit(self):
        with self.operation_lock:
            if not self.atomic_depth:
                super().commit()

    def rollback(self):
        with self.operation_lock:
            super().rollback()


class CatalogModel:
    """SQLite katalog, 3 seviyeli RAPTOR hiyerarşik veri modeli, FTS5 ve iş kuyruğu katmanı."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30, isolation_level=None, factory=CatalogConnection)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 30000;")
        self._write_lock = self._conn.operation_lock
        self._close_hooks: list[Any] = []
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode = WAL;
            PRAGMA synchronous = NORMAL;
            PRAGMA busy_timeout = 30000;
            PRAGMA temp_store = MEMORY;
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_path TEXT NOT NULL UNIQUE,
                file_name TEXT NOT NULL,
                extension TEXT NOT NULL,
                category TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT,
                modified_at TEXT,
                health_status TEXT NOT NULL,
                confidentiality TEXT NOT NULL DEFAULT 'internal',
                status_detail TEXT,
                page_or_sheet_count INTEGER NOT NULL DEFAULT 0,
                is_indexed INTEGER NOT NULL DEFAULT 0,
                indexed_at TEXT
            );

            -- Faz 2 Tablo 1: document_versions (Dosya sürümleri ve SHA-256)
            CREATE TABLE IF NOT EXISTS document_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                version_number INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                modified_at TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE
            );

            -- Faz 2 Tablo 7: index_versions (Model ve indeks sürümleri)
            CREATE TABLE IF NOT EXISTS index_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version_tag TEXT NOT NULL UNIQUE,
                llm_model TEXT NOT NULL,
                embedding_model TEXT NOT NULL,
                prompt_template_version TEXT NOT NULL,
                chunking_strategy TEXT NOT NULL,
                created_at TEXT NOT NULL,
                is_current INTEGER NOT NULL DEFAULT 1
            );

            -- Faz 2 Tablo 2: sections (Başlık hiyerarşisi ve kaynak konumları)
            CREATE TABLE IF NOT EXISTS sections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                version_id INTEGER,
                section_id TEXT NOT NULL,
                title TEXT NOT NULL,
                level INTEGER NOT NULL,
                parent_section_id TEXT,
                section_path TEXT NOT NULL,
                element_type TEXT NOT NULL,
                page_start INTEGER NOT NULL,
                page_end INTEGER NOT NULL,
                char_start INTEGER NOT NULL,
                char_end INTEGER NOT NULL,
                content TEXT NOT NULL,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (version_id) REFERENCES document_versions(id) ON DELETE SET NULL
            );

            -- Seviye 3: Orijinal İçerik (chunks, chunks_fts, cells)
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                chunk_index INTEGER NOT NULL,
                text TEXT NOT NULL,
                normalized_text TEXT NOT NULL,
                char_start INTEGER NOT NULL,
                char_end INTEGER NOT NULL,
                page_number INTEGER,
                section_title TEXT,
                section_id TEXT,
                section_path TEXT,
                element_type TEXT NOT NULL DEFAULT 'paragraph',
                is_table INTEGER NOT NULL DEFAULT 0,
                embedding_json TEXT,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                text,
                normalized_text,
                file_name,
                section_title
            );

            CREATE TABLE IF NOT EXISTS cells (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                sheet_name TEXT NOT NULL,
                cell_address TEXT NOT NULL,
                row_index INTEGER NOT NULL,
                col_index INTEGER NOT NULL,
                raw_value TEXT NOT NULL,
                data_type TEXT NOT NULL,
                column_header TEXT,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE
            );

            -- Faz 2 Tablo 3 (Seviye 2): section_profiles (Bölüm anlam kartları)
            CREATE TABLE IF NOT EXISTS section_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                version_id INTEGER NOT NULL,
                index_version_id INTEGER NOT NULL,
                section_db_id INTEGER NOT NULL,
                section_id TEXT NOT NULL,
                section_title TEXT NOT NULL,
                section_path TEXT NOT NULL,
                page_start INTEGER NOT NULL,
                page_end INTEGER NOT NULL,
                char_start INTEGER NOT NULL,
                char_end INTEGER NOT NULL,
                summary TEXT NOT NULL,
                normalized_summary TEXT NOT NULL,
                key_concepts_json TEXT NOT NULL DEFAULT '[]',
                key_amounts_json TEXT NOT NULL DEFAULT '[]',
                key_dates_json TEXT NOT NULL DEFAULT '[]',
                exceptions_notes_json TEXT NOT NULL DEFAULT '[]',
                source_chunk_ids_json TEXT NOT NULL DEFAULT '[]',
                embedding_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (version_id) REFERENCES document_versions(id) ON DELETE CASCADE,
                FOREIGN KEY (index_version_id) REFERENCES index_versions(id) ON DELETE CASCADE,
                FOREIGN KEY (section_db_id) REFERENCES sections(id) ON DELETE CASCADE
            );

            -- Faz 2 Tablo 4 (Seviye 1): document_profiles (Belge anlam kartları)
            CREATE TABLE IF NOT EXISTS document_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                version_id INTEGER NOT NULL,
                index_version_id INTEGER NOT NULL,
                document_type TEXT NOT NULL,
                subject TEXT NOT NULL,
                purpose TEXT NOT NULL,
                scope TEXT NOT NULL,
                overall_summary TEXT NOT NULL,
                normalized_summary TEXT NOT NULL,
                key_entities_json TEXT NOT NULL DEFAULT '[]',
                related_project_codes_json TEXT NOT NULL DEFAULT '[]',
                section_map_json TEXT NOT NULL DEFAULT '[]',
                section_profile_ids_json TEXT NOT NULL DEFAULT '[]',
                embedding_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (version_id) REFERENCES document_versions(id) ON DELETE CASCADE,
                FOREIGN KEY (index_version_id) REFERENCES index_versions(id) ON DELETE CASCADE
            );

            -- Faz 2 Tablo 5: extracted_facts (Kaynaklı bilgi ve varlık adayları)
            CREATE TABLE IF NOT EXISTS extracted_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                version_id INTEGER NOT NULL,
                section_db_id INTEGER,
                chunk_id INTEGER,
                fact_type TEXT NOT NULL,
                fact_key TEXT NOT NULL,
                fact_value TEXT NOT NULL,
                unit TEXT,
                page_number INTEGER NOT NULL DEFAULT 1,
                char_start INTEGER NOT NULL DEFAULT 0,
                char_end INTEGER NOT NULL DEFAULT 0,
                evidence_quote TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 1.0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (version_id) REFERENCES document_versions(id) ON DELETE CASCADE,
                FOREIGN KEY (section_db_id) REFERENCES sections(id) ON DELETE SET NULL,
                FOREIGN KEY (chunk_id) REFERENCES chunks(id) ON DELETE SET NULL
            );

            -- Faz 2 Tablo 6: processing_jobs (İşlem kuyruğu ve ilerleme)
            CREATE TABLE IF NOT EXISTS processing_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                version_id INTEGER NOT NULL,
                index_version_id INTEGER NOT NULL,
                section_db_id INTEGER,
                job_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                max_retries INTEGER NOT NULL DEFAULT 3,
                error_message TEXT,
                started_at TEXT,
                completed_at TEXT,
                FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (version_id) REFERENCES document_versions(id) ON DELETE CASCADE,
                FOREIGN KEY (index_version_id) REFERENCES index_versions(id) ON DELETE CASCADE,
                FOREIGN KEY (section_db_id) REFERENCES sections(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS baseline_evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                evaluated_at TEXT NOT NULL,
                total_questions INTEGER NOT NULL,
                hit_rate_at_1 REAL NOT NULL,
                hit_rate_at_5 REAL NOT NULL,
                hit_rate_at_10 REAL NOT NULL,
                mean_keyword_recall REAL NOT NULL,
                abstention_accuracy REAL NOT NULL,
                mean_latency_ms REAL NOT NULL,
                p95_latency_ms REAL NOT NULL,
                report_json TEXT NOT NULL
            );

            -- Faz 7: document_relations (Belgeler ve Varlıklar Arası İlişki Grafı)
            CREATE TABLE IF NOT EXISTS document_relations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_doc_id INTEGER NOT NULL,
                target_doc_id INTEGER,
                relation_type TEXT NOT NULL,
                relation_key TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 1.0,
                evidence_quote TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY (source_doc_id) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY (target_doc_id) REFERENCES documents(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_doc_rel_key ON document_relations(relation_key);
            CREATE INDEX IF NOT EXISTS idx_doc_rel_source ON document_relations(source_doc_id);
            CREATE INDEX IF NOT EXISTS idx_doc_rel_target ON document_relations(target_doc_id);

            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'assistant',
                model_name TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                mode TEXT,
                meta TEXT,
                provider_used TEXT,
                thinking TEXT,
                citations_json TEXT NOT NULL DEFAULT '[]',
                notes_json TEXT NOT NULL DEFAULT '[]',
                executed_scripts_json TEXT NOT NULL DEFAULT '[]',
                file_exports_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'completed',
                coverage_json TEXT NOT NULL DEFAULT '{}',
                calculations_json TEXT NOT NULL DEFAULT '[]',
                warnings_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id);
            """
        )
        self._conn.commit()
        self._migrate_phase012()
        self.ensure_default_index_version()
        self._ensure_profile_search_indexes()

    def _migrate_phase012(self):
        """Additive migration. Retain all available old content and IDs."""
        if "is_deleted" not in {r[1] for r in self._conn.execute("PRAGMA table_info(documents)")}:
            self._conn.execute("ALTER TABLE documents ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0")
        for table in ("chunks", "cells"):
            columns = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if "version_id" not in columns:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN version_id INTEGER REFERENCES document_versions(id)")
                self._conn.execute(f"UPDATE {table} SET version_id=(SELECT id FROM document_versions v WHERE v.doc_id={table}.doc_id AND v.is_active=1 ORDER BY v.id DESC LIMIT 1)")
            self._conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_version ON {table}(version_id)")
        cell_columns = {r[1] for r in self._conn.execute('PRAGMA table_info(cells)')}
        for name in ('formula', 'cached_value'):
            if name not in cell_columns:
                self._conn.execute(f'ALTER TABLE cells ADD COLUMN {name} TEXT')
        for table in ("section_profiles", "document_profiles"):
            columns = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if "analysis_state" not in columns:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN analysis_state TEXT NOT NULL DEFAULT 'draft'")
                self._conn.execute(f"UPDATE {table} SET analysis_state='legacy_unverified'")
        chat_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(chat_messages)")}
        for col_name, col_def in (
            ("status", "TEXT NOT NULL DEFAULT 'completed'"),
            ("coverage_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("calculations_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("warnings_json", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if col_name not in chat_cols:
                self._conn.execute(f"ALTER TABLE chat_messages ADD COLUMN {col_name} {col_def}")
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS source_extractions (
                version_id INTEGER PRIMARY KEY REFERENCES document_versions(id) ON DELETE CASCADE,
                pipeline_version TEXT NOT NULL, full_text TEXT NOT NULL,
                extraction_json TEXT NOT NULL, captured_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ingestion_events (
                id INTEGER PRIMARY KEY, file_path TEXT NOT NULL, status TEXT NOT NULL,
                detail TEXT NOT NULL, recorded_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS task_runs (
                task_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL,
                session_id TEXT,
                query TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                model_name TEXT,
                model_digest TEXT,
                source_versions_json TEXT NOT NULL DEFAULT '[]',
                error_message TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                metrics_json TEXT NOT NULL DEFAULT '{}',
                attempt_count INTEGER NOT NULL DEFAULT 1,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE TABLE IF NOT EXISTS task_steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES task_runs(task_id) ON DELETE CASCADE,
                step_name TEXT NOT NULL,
                step_order INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                started_at TEXT,
                finished_at TEXT,
                duration_ms REAL,
                input_json TEXT NOT NULL DEFAULT '{}',
                output_json TEXT NOT NULL DEFAULT '{}',
                error_message TEXT,
                metrics_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(task_id, step_name)
            );
            CREATE INDEX IF NOT EXISTS idx_task_runs_status ON task_runs(status, updated_at);
            CREATE INDEX IF NOT EXISTS idx_task_steps_task ON task_steps(task_id, step_order);
            CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
            INSERT OR IGNORE INTO schema_migrations VALUES(2, datetime('now'));
            CREATE INDEX IF NOT EXISTS idx_sections_version ON sections(version_id);
            CREATE INDEX IF NOT EXISTS idx_chunks_section_version ON chunks(doc_id,version_id,section_id,chunk_index);
            CREATE INDEX IF NOT EXISTS idx_cells_doc_version ON cells(doc_id,version_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_identity ON processing_jobs(doc_id,version_id,index_version_id,section_db_id,job_type);
            CREATE INDEX IF NOT EXISTS idx_section_profiles_version ON section_profiles(doc_id,version_id);
            CREATE INDEX IF NOT EXISTS idx_facts_version ON extracted_facts(doc_id,version_id);
            CREATE TABLE IF NOT EXISTS migration_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                migration_id TEXT NOT NULL UNIQUE,
                stage_name TEXT NOT NULL,
                status TEXT NOT NULL,
                data_snapshot_id TEXT,
                data_snapshot_sha256 TEXT,
                manifest_path TEXT,
                index_version_tag TEXT NOT NULL,
                llm_model TEXT NOT NULL,
                llm_digest TEXT,
                embedding_model TEXT NOT NULL,
                embedding_dim INTEGER,
                chunking_strategy TEXT NOT NULL,
                prompt_template_version TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                scope_summary_json TEXT NOT NULL DEFAULT '{}',
                rollback_plan_json TEXT NOT NULL DEFAULT '[]',
                notes TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_migration_ledger_created ON migration_ledger(created_at DESC);
        """)
        self._conn.commit()

    @contextmanager
    def atomic(self):
        """One file's metadata/content/profiles/jobs commit together or not at all."""
        with self._write_lock:
            outer = self._conn.atomic_depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._conn.atomic_depth += 1
            try:
                yield
            except BaseException:
                if outer:
                    self._conn.rollback()
                raise
            else:
                if outer:
                    sqlite3.Connection.commit(self._conn)
            finally:
                self._conn.atomic_depth -= 1

    def get_extraction(self, version_id):
        row = self._conn.execute("SELECT * FROM source_extractions WHERE version_id=?", (version_id,)).fetchone()
        return dict(row) if row else None

    def get_version_hierarchy(self, doc_id, version_id):
        output = {}
        for table in ('sections', 'document_profiles', 'section_profiles', 'extracted_facts'):
            output[table] = [dict(row) for row in self._conn.execute(
                f'SELECT * FROM {table} WHERE doc_id=? AND version_id=? ORDER BY id', (doc_id,version_id))]
        return output

    def get_document_versions(self, doc_id):
        return [dict(r) for r in self._conn.execute(
            "SELECT * FROM document_versions WHERE doc_id=? ORDER BY version_number DESC", (doc_id,))]

    @staticmethod
    def _merge_overlapping_chunks(chunk_rows: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        """Örtüşen parça metinlerini yineleme yapmadan birleştirir ve karakter konumlarını korur."""
        accum = ""
        spans: list[dict[str, Any]] = []
        prev_end_orig: Optional[int] = None
        for row in chunk_rows:
            raw_txt = str(row.get("text") or "")
            if not raw_txt.strip():
                continue
            c_start_orig = row.get("char_start")
            c_end_orig = row.get("char_end")
            overlap_trim = 0

            if accum:
                # 1) Exact suffix-prefix overlap detection
                max_ov = min(len(accum), len(raw_txt), 500)
                for k in range(max_ov, 11, -1):
                    if accum.endswith(raw_txt[:k]):
                        overlap_trim = k
                        break
                # 2) Fallback: char_start/char_end overlap when whitespace slightly differs
                if (
                    overlap_trim == 0
                    and prev_end_orig is not None
                    and c_start_orig is not None
                    and c_end_orig is not None
                    and int(c_start_orig) < prev_end_orig
                    and int(c_end_orig) > prev_end_orig
                ):
                    est_ov = prev_end_orig - int(c_start_orig)
                    if 0 < est_ov < len(raw_txt):
                        cand_prefix = raw_txt[:est_ov].strip()
                        if cand_prefix and cand_prefix in accum[-max(len(cand_prefix) + 40, 200):]:
                            overlap_trim = est_ov

            append_part = raw_txt[overlap_trim:] if overlap_trim > 0 else raw_txt
            if accum and overlap_trim == 0:
                needs_sep = not (
                    prev_end_orig is not None
                    and c_start_orig is not None
                    and int(c_start_orig) == prev_end_orig
                )
                if needs_sep and not accum.endswith("\n") and not append_part.startswith("\n"):
                    accum += "\n\n"
            span_start = len(accum)
            accum += append_part
            span_end = len(accum)
            if c_end_orig is not None:
                prev_end_orig = int(c_end_orig)
            spans.append(
                {
                    "chunk_index": row.get("chunk_index"),
                    "char_start": span_start,
                    "char_end": span_end,
                    "page_number": row.get("page_number"),
                    "section_id": row.get("section_id"),
                    "section_title": row.get("section_title"),
                }
            )
        return accum, spans

    def get_document_canonical_text(
        self,
        doc_id: int,
        version_id: Optional[int] = None,
    ) -> Optional[dict[str, Any]]:
        """Belgenin istenen (veya aktif) sürümü için tam kaynak metnini ve konum haritasını döner."""
        doc = self.get_document_by_id(doc_id)
        if not doc:
            return None

        if version_id is not None:
            ver_row = self._conn.execute(
                "SELECT * FROM document_versions WHERE id = ? AND doc_id = ?",
                (int(version_id), int(doc_id)),
            ).fetchone()
            version = dict(ver_row) if ver_row else None
        else:
            version = self.get_active_document_version(doc_id)

        if not version:
            return {
                "doc_id": int(doc_id),
                "file_name": doc["file_name"],
                "file_path": doc["file_path"],
                "version_id": None,
                "version_number": None,
                "sha256": doc.get("sha256"),
                "source_kind": "empty",
                "full_text": "",
                "total_chars": 0,
                "sections": [],
                "spans": [],
                "has_snapshot": False,
            }

        ver_id = int(version["id"])
        snapshot = self.get_extraction(ver_id)
        sec_rows = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM sections WHERE doc_id = ? AND version_id = ? ORDER BY char_start ASC, id ASC",
                (int(doc_id), ver_id),
            ).fetchall()
        ]
        chunk_rows = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM chunks WHERE doc_id = ? AND version_id = ? ORDER BY chunk_index ASC",
                (int(doc_id), ver_id),
            ).fetchall()
        ]

        ext_sections: list[dict[str, Any]] = []
        if snapshot:
            full_text = str(snapshot.get("full_text") or "")
            source_kind = "snapshot"
            has_snapshot = True
            try:
                ext_obj = json.loads(snapshot.get("extraction_json") or "{}")
                if isinstance(ext_obj, dict) and isinstance(ext_obj.get("sections"), list):
                    ext_sections = ext_obj["sections"]
            except ValueError:
                ext_sections = []
            spans = [
                {
                    "chunk_index": r.get("chunk_index"),
                    "char_start": r.get("char_start"),
                    "char_end": r.get("char_end"),
                    "page_number": r.get("page_number"),
                    "section_id": r.get("section_id"),
                    "section_title": r.get("section_title"),
                }
                for r in chunk_rows
            ]
        else:
            full_text, spans = self._merge_overlapping_chunks(chunk_rows)
            source_kind = "chunks_dedup"
            has_snapshot = False

        sections = ext_sections if ext_sections else sec_rows
        return {
            "doc_id": int(doc_id),
            "file_name": doc["file_name"],
            "file_path": doc["file_path"],
            "version_id": ver_id,
            "version_number": version.get("version_number"),
            "sha256": version.get("sha256") or doc.get("sha256"),
            "source_kind": source_kind,
            "full_text": full_text,
            "total_chars": len(full_text),
            "sections": sections,
            "spans": spans,
            "has_snapshot": has_snapshot,
        }

    @staticmethod
    def _parse_cursor_offset(cursor: Optional[str]) -> Optional[int]:
        if cursor is None:
            return None
        s = str(cursor).strip()
        if not s:
            return None
        if s.startswith("offset:"):
            s = s.split(":", 1)[1].strip()
        try:
            return max(0, int(s))
        except ValueError:
            return None

    @staticmethod
    def _resolve_pages_for_range(
        start: int,
        end: int,
        sections: list[dict[str, Any]],
        spans: list[dict[str, Any]],
    ) -> tuple[Optional[int], Optional[int]]:
        pages: list[int] = []
        for sec in sections:
            for ps in sec.get("page_spans") or []:
                pnum = ps.get("page_number")
                s_c = int(ps.get("char_start") or 0)
                e_c = int(ps.get("char_end") or 0)
                if pnum and int(pnum) > 0 and e_c > start and s_c < end:
                    pages.append(int(pnum))
            if not (sec.get("page_spans") or []):
                p_start = int(sec.get("page_start") or 0)
                p_end = int(sec.get("page_end") or 0)
                s_c = int(sec.get("char_start") or 0)
                e_c = int(sec.get("char_end") or 0)
                if p_start > 0 and (e_c == 0 or (e_c > start and s_c < end)):
                    pages.append(p_start)
                    if p_end >= p_start:
                        pages.append(p_end)
        for sp in spans:
            pnum = sp.get("page_number")
            s_c = int(sp.get("char_start") or 0)
            e_c = int(sp.get("char_end") or 0)
            if pnum and int(pnum) > 0 and (e_c == 0 or (e_c > start and s_c < end)):
                pages.append(int(pnum))
        if not pages:
            return None, None
        return min(pages), max(pages)

    def read_document_range(
        self,
        doc_id: int,
        version_id: Optional[int] = None,
        offset: Optional[int] = None,
        limit: int = 8000,
        cursor: Optional[str] = None,
        section_id: Optional[str] = None,
        query: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Belgenin belirtilen sürümünü sayfalı, bölüm veya sorgu odaklı olarak okur; tam kapsam döner."""
        canonical = self.get_document_canonical_text(doc_id=doc_id, version_id=version_id)
        if canonical is None:
            return {
                "found": False,
                "doc_id": doc_id,
                "version_id": version_id,
                "text": "",
                "content": "",
                "total_chars": 0,
                "char_start": 0,
                "char_end": 0,
                "covered_chars": 0,
                "coverage_ratio": 0.0,
                "covered_ranges": [],
                "has_more": False,
                "next_cursor": None,
                "is_complete_document": False,
                "coverage_label": "Belge bulunamadı",
                "page_start": None,
                "page_end": None,
                "page_number": None,
                "matched_ranges": [],
            }

        full_text: str = canonical["full_text"]
        total_chars = len(full_text)
        sections: list[dict[str, Any]] = canonical["sections"]
        spans: list[dict[str, Any]] = canonical["spans"]
        try:
            safe_limit = max(200, min(24000, int(limit)))
        except (TypeError, ValueError):
            safe_limit = 8000

        parsed_cursor = self._parse_cursor_offset(cursor)
        start_pos = max(0, int(offset)) if offset is not None else (parsed_cursor or 0)
        if start_pos > total_chars:
            start_pos = total_chars

        # 1) Bölüm ID ile okuma
        if section_id:
            target_sec = next(
                (s for s in sections if str(s.get("section_id") or "") == str(section_id).strip()),
                None,
            )
            if target_sec is not None:
                sec_start = max(0, int(target_sec.get("char_start") or 0))
                sec_end = min(total_chars, int(target_sec.get("char_end") or 0))
                if sec_end <= sec_start and target_sec.get("content"):
                    txt = str(target_sec["content"])
                    found_at = full_text.find(txt)
                    if found_at >= 0:
                        sec_start, sec_end = found_at, found_at + len(txt)
                local_start = sec_start + start_pos if offset is not None or parsed_cursor is not None else sec_start
                local_start = min(local_start, sec_end)
                local_end = min(sec_end, local_start + safe_limit)
                text_out = full_text[local_start:local_end] if sec_end > sec_start else str(target_sec.get("content") or "")[:safe_limit]
                p_start, p_end = self._resolve_pages_for_range(local_start, local_end, sections, spans)
                has_more_sec = local_end < sec_end
                cov_chars = max(0, local_end - local_start) if text_out else 0
                return {
                    **{k: canonical[k] for k in ("doc_id", "file_name", "file_path", "version_id", "version_number", "sha256", "source_kind", "has_snapshot")},
                    "found": True,
                    "text": text_out,
                    "content": text_out,
                    "total_chars": total_chars,
                    "char_start": local_start,
                    "char_end": local_end,
                    "covered_chars": cov_chars,
                    "coverage_ratio": round(cov_chars / max(1, total_chars), 4) if total_chars > 0 else 0.0,
                    "covered_ranges": [[local_start, local_end]] if text_out else [],
                    "has_more": has_more_sec,
                    "next_cursor": f"offset:{local_end - sec_start}" if has_more_sec else None,
                    "is_complete_document": bool(local_start == 0 and local_end >= total_chars and total_chars > 0),
                    "coverage_label": "Tam belge" if (local_start == 0 and local_end >= total_chars and total_chars > 0) else f"Bölüm: {target_sec.get('title') or section_id}",
                    "section_id": str(section_id),
                    "section_title": str(target_sec.get("title") or section_id),
                    "page_start": p_start,
                    "page_end": p_end,
                    "page_number": p_start,
                    "matched_ranges": [{"char_start": local_start, "char_end": local_end, "page_number": p_start, "section_id": str(section_id)}],
                }

        # 2) Sorgu odaklı tam belge taraması (baş, orta ve 14.000 karakter sonrası son bölümler dahil)
        if query and str(query).strip() and total_chars > 0:
            q_str = str(query).strip()
            norm_q = normalize_turkish(q_str.lower())
            q_stop = {
                "nedir", "nelerdir", "nasil", "kac", "hangi", "bu", "bir", "ile",
                "icin", "olan", "ve", "veya", "hakkinda", "ilgili", "bul", "getir",
                "ozetle", "acikla", "goster", "belge", "belgesi", "belgesindeki",
            }
            q_tokens_all = [
                tok for tok in re.findall(r"[a-z0-9%]+", norm_q)
                if len(tok) >= 2 and tok not in q_stop
            ]
            fname_norm = normalize_turkish(str(canonical.get("file_name") or "").lower())
            fname_tokens = set(re.findall(r"[a-z0-9]+", fname_norm))
            for fn_tok in list(fname_tokens):
                fname_tokens.update(re.findall(r"[a-z]+|[0-9]+", fn_tok))
            q_tokens = [tok for tok in q_tokens_all if tok not in fname_tokens] or q_tokens_all
            # Build candidate windows covering the entire full_text without overlap
            win_size = min(700, max(450, safe_limit // 5))
            windows: list[tuple[int, int]] = []
            pos = 0
            while pos < total_chars:
                end = min(total_chars, pos + win_size)
                if end < total_chars:
                    br = max(full_text.rfind("\n", pos + win_size // 2, end), full_text.rfind(". ", pos + win_size // 2, end))
                    if br > pos:
                        end = br + 1
                windows.append((pos, end))
                pos = end

            scored_wins: list[tuple[float, int, int]] = []
            for w_start, w_end in windows:
                w_txt = full_text[w_start:w_end]
                w_norm = normalize_turkish(w_txt.lower())
                sc = 0.0
                if norm_q and norm_q in w_norm:
                    sc += 10.0
                for tok in q_tokens:
                    if tok in w_norm:
                        sc += 2.0 if tok.isdigit() or len(tok) >= 5 else 1.0
                if sc > 0:
                    scored_wins.append((sc, w_start, w_end))

            if scored_wins:
                scored_wins.sort(key=lambda item: (-item[0], item[1]))
                top_sc = scored_wins[0][0]
                if top_sc >= 5.0:
                    min_keep_sc = max(2.0, top_sc * 0.55)
                elif top_sc >= 3.0:
                    min_keep_sc = max(1.5, top_sc * 0.40)
                else:
                    min_keep_sc = 0.0
                selected_wins: list[tuple[int, int]] = []
                used_chars = 0
                for sc, ws, we in scored_wins:
                    if selected_wins and sc < min_keep_sc:
                        continue
                    w_len = we - ws
                    if selected_wins and used_chars + w_len > safe_limit:
                        continue
                    selected_wins.append((ws, we))
                    used_chars += w_len
                    if used_chars >= safe_limit:
                        break

                # Expand adjacent neighbors for contiguous context when room allows
                parts: list[str] = []
                matched_meta: list[dict[str, Any]] = []
                for ws, we in selected_wins:
                    ps, pe = self._resolve_pages_for_range(ws, we, sections, spans)
                    page_tag = f" | Sayfa {ps}" if ps else ""
                    parts.append(f"[Konum: {ws}–{we} / {total_chars} karakter{page_tag}]\n{full_text[ws:we].strip()}")
                    matched_meta.append({"char_start": ws, "char_end": we, "page_number": ps})

                text_out = "\n\n---\n\n".join(parts)
                r_start = min(ws for ws, _ in selected_wins)
                r_end = max(we for _, we in selected_wins)
                p_start, p_end = self._resolve_pages_for_range(r_start, r_end, sections, spans)
                is_complete = len(selected_wins) == len(windows)
                has_more_q = len(scored_wins) > len(selected_wins)
                cov_chars = sum(we - ws for ws, we in selected_wins)
                return {
                    **{k: canonical[k] for k in ("doc_id", "file_name", "file_path", "version_id", "version_number", "sha256", "source_kind", "has_snapshot")},
                    "found": True,
                    "text": text_out,
                    "content": text_out,
                    "total_chars": total_chars,
                    "char_start": r_start,
                    "char_end": r_end,
                    "covered_chars": cov_chars,
                    "coverage_ratio": round(cov_chars / max(1, total_chars), 4),
                    "covered_ranges": [[ws, we] for ws, we in selected_wins],
                    "has_more": has_more_q,
                    "next_cursor": f"offset:{r_end}" if (not is_complete and r_end < total_chars) else None,
                    "is_complete_document": is_complete,
                    "coverage_label": "Tam belge" if is_complete else f"Sorgu odaklı kesit ({len(selected_wins)}/{len(windows)} aralık)",
                    "section_id": None,
                    "section_title": "Tam belge" if is_complete else "Sorgu odaklı kesit",
                    "page_start": p_start,
                    "page_end": p_end,
                    "page_number": p_start,
                    "matched_ranges": matched_meta,
                }

        # 3) Sıralı sayfalı okuma (offset / limit)
        if total_chars == 0:
            return {
                **{k: canonical[k] for k in ("doc_id", "file_name", "file_path", "version_id", "version_number", "sha256", "source_kind", "has_snapshot")},
                "found": False,
                "text": "",
                "content": "",
                "total_chars": 0,
                "char_start": 0,
                "char_end": 0,
                "covered_chars": 0,
                "coverage_ratio": 0.0,
                "covered_ranges": [],
                "has_more": False,
                "next_cursor": None,
                "is_complete_document": False,
                "coverage_label": "Boş içerik",
                "section_id": None,
                "section_title": "Boş içerik",
                "page_start": None,
                "page_end": None,
                "page_number": None,
                "matched_ranges": [],
            }

        end_pos = min(total_chars, start_pos + safe_limit)
        if end_pos < total_chars and safe_limit >= 400:
            br = max(
                full_text.rfind("\n", start_pos + safe_limit // 2, end_pos),
                full_text.rfind(". ", start_pos + safe_limit // 2, end_pos),
            )
            if br > start_pos:
                end_pos = br + 1

        text_out = full_text[start_pos:end_pos]
        has_more = end_pos < total_chars
        is_complete = bool(start_pos == 0 and end_pos >= total_chars)
        p_start, p_end = self._resolve_pages_for_range(start_pos, end_pos, sections, spans)
        cov_chars = max(0, end_pos - start_pos)
        return {
            **{k: canonical[k] for k in ("doc_id", "file_name", "file_path", "version_id", "version_number", "sha256", "source_kind", "has_snapshot")},
            "found": True,
            "text": text_out,
            "content": text_out,
            "total_chars": total_chars,
            "char_start": start_pos,
            "char_end": end_pos,
            "covered_chars": cov_chars,
            "coverage_ratio": round(cov_chars / max(1, total_chars), 4),
            "covered_ranges": [[start_pos, end_pos]],
            "has_more": has_more,
            "next_cursor": f"offset:{end_pos}" if has_more else None,
            "is_complete_document": is_complete,
            "coverage_label": "Tam belge" if is_complete else f"Kısmi aralık ({start_pos}–{end_pos} / {total_chars})",
            "section_id": None,
            "section_title": "Tam belge" if is_complete else f"Karakter {start_pos}–{end_pos}",
            "page_start": p_start,
            "page_end": p_end,
            "page_number": p_start,
            "matched_ranges": [{"char_start": start_pos, "char_end": end_pos, "page_number": p_start}],
        }

    def ensure_default_index_version(
        self,
        version_tag: str = "idx-v2.0-source",
        llm_model: str = "qwen3:8b",
        embedding_model: str = "deterministic-hash-512",
        prompt_template_version: str = "draft-rules-v2",
        chunking_strategy: str = "structural_section_aware",
    ) -> int:
        """Varsayılan `index_versions` kaydını oluşturur veya mevcut ID'yi döner."""
        cur = self._conn.cursor()
        row = cur.execute(
            "SELECT id FROM index_versions WHERE version_tag = ?",
            (version_tag,),
        ).fetchone()
        if row:
            return int(row["id"])

        cur.execute("UPDATE index_versions SET is_current = 0")
        cur.execute(
            """
            INSERT INTO index_versions (
                version_tag, llm_model, embedding_model,
                prompt_template_version, chunking_strategy, created_at, is_current
            ) VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            (
                version_tag,
                llm_model,
                embedding_model,
                prompt_template_version,
                chunking_strategy,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def _record_document_version(
        self,
        doc_id: int,
        sha256: Optional[str],
        size_bytes: int,
        modified_at: str,
        force_new: bool = False,
    ) -> int:
        """Belgenin SHA-256 özetine göre `document_versions` kaydını oluşturur veya aktif sürümü döner."""
        cur = self._conn.cursor()
        safe_sha = sha256 or ""
        active = cur.execute(
            "SELECT id, sha256, version_number FROM document_versions WHERE doc_id = ? AND is_active = 1",
            (doc_id,),
        ).fetchone()

        if active and safe_sha and active["sha256"] == safe_sha and not force_new:
            return int(active["id"])

        next_ver = cur.execute("SELECT COALESCE(MAX(version_number),0)+1 FROM document_versions WHERE doc_id=?", (doc_id,)).fetchone()[0]
        if active:
            next_ver = int(active["version_number"]) + 1
            cur.execute("UPDATE document_versions SET is_active = 0 WHERE doc_id = ?", (doc_id,))

        cur.execute(
            """
            INSERT INTO document_versions (
                doc_id, version_number, sha256, size_bytes, modified_at, recorded_at, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            (
                doc_id,
                next_ver,
                safe_sha,
                size_bytes,
                modified_at or datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        return int(cur.lastrowid)

    def upsert_document(self, *args, **kwargs):
        with self.atomic():
            return self._upsert_document(*args, **kwargs)

    def _upsert_document(
        self,
        record: FileInventoryRecord,
        chunks: list[ExtractedChunk],
        cells: list[ExtractedCell],
        embeddings: Optional[list[list[float]]] = None,
        sections: Optional[list[DocumentSection]] = None,
        force_reindex: bool = False,
    ) -> int:
        """Belgeyi, sürümünü (`document_versions`), bölümlerini (`sections`), parçalarını (`chunks`) ve hücrelerini kaydeder.

        Yol haritası Kural 4: Okunamayan/bozuk/şifreli/boş belgeler is_indexed=0 olarak işaretlenir.
        """
        is_indexable = record.health_status in (
            FileHealthStatus.HEALTHY,
            FileHealthStatus.PARTIAL_NEEDS_OCR,
        ) and (len(chunks) > 0 or len(cells) > 0)

        now_iso = datetime.now(timezone.utc).isoformat()
        cur = self._conn.cursor()

        existing = cur.execute(
            "SELECT id, sha256, is_indexed, is_deleted FROM documents WHERE file_path = ?",
            (record.path,),
        ).fetchone()

        if not force_reindex and existing and not existing["is_deleted"] and record.sha256 and existing["sha256"] == record.sha256 and existing["is_indexed"] == int(is_indexable):
            cur.execute("UPDATE documents SET confidentiality = ?, health_status = ?, status_detail = ? WHERE id = ?",
                        (record.confidentiality.value, record.health_status.value, record.status_detail, existing["id"]))
            self._conn.commit()
            return int(existing["id"])

        if existing:
            doc_id = int(existing["id"])
            cur.execute("UPDATE documents SET is_deleted=0 WHERE id=?", (doc_id,))
            old_chunk_ids = [
                r["id"] for r in cur.execute("SELECT id FROM chunks WHERE doc_id = ?", (doc_id,)).fetchall()
            ]
            for i in range(0, len(old_chunk_ids), 500):
                batch_ids = old_chunk_ids[i : i + 500]
                placeholders = ",".join("?" for _ in batch_ids)
                cur.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({placeholders})", tuple(batch_ids))
            # Historical rows stay immutable. Only the active search entries are removed.
            cur.execute("UPDATE processing_jobs SET status='skipped', error_message='Yeni belge sürümü' WHERE doc_id=? AND status IN ('pending','failed')", (doc_id,))
            cur.execute("DELETE FROM document_relations WHERE source_doc_id=? OR target_doc_id=?", (doc_id, doc_id))
            cur.execute(
                """
                UPDATE documents
                SET file_name = ?, extension = ?, category = ?, size_bytes = ?,
                    sha256 = ?, modified_at = ?, health_status = ?, confidentiality = ?,
                    status_detail = ?, page_or_sheet_count = ?, is_indexed = ?, indexed_at = ?
                WHERE id = ?
                """,
                (
                    record.name,
                    record.extension,
                    record.category.value,
                    record.size_bytes,
                    record.sha256,
                    record.modified_at,
                    record.health_status.value,
                    record.confidentiality.value,
                    record.status_detail,
                    record.page_or_sheet_count,
                    1 if is_indexable else 0,
                    now_iso if is_indexable else None,
                    doc_id,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO documents (
                    file_path, file_name, extension, category, size_bytes,
                    sha256, modified_at, health_status, confidentiality,
                    status_detail, page_or_sheet_count, is_indexed, indexed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.path,
                    record.name,
                    record.extension,
                    record.category.value,
                    record.size_bytes,
                    record.sha256,
                    record.modified_at,
                    record.health_status.value,
                    record.confidentiality.value,
                    record.status_detail,
                    record.page_or_sheet_count,
                    1 if is_indexable else 0,
                    now_iso if is_indexable else None,
                ),
            )
            doc_id = int(cur.lastrowid)

        version_id = self._record_document_version(
            doc_id=doc_id,
            sha256=record.sha256,
            size_bytes=record.size_bytes,
            modified_at=record.modified_at,
            force_new=bool(existing),
        )

        if is_indexable:
            if sections:
                cur.executemany(
                    """
                    INSERT INTO sections (
                        doc_id, version_id, section_id, title, level, parent_section_id,
                        section_path, element_type, page_start, page_end,
                        char_start, char_end, content
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            doc_id,
                            version_id,
                            sec.section_id,
                            sec.title,
                            sec.level,
                            sec.parent_section_id,
                            sec.section_path,
                            sec.element_type.value,
                            sec.page_start,
                            sec.page_end,
                            sec.char_start,
                            sec.char_end,
                            sec.content,
                        )
                        for sec in sections
                    ],
                )

            for idx, ch in enumerate(chunks):
                norm_txt = normalize_turkish(ch.text)
                emb_json = json.dumps(embeddings[idx]) if embeddings and idx < len(embeddings) else None
                cur.execute(
                    """
                    INSERT INTO chunks (
                        doc_id, version_id, chunk_index, text, normalized_text,
                        char_start, char_end, page_number, section_title,
                        section_id, section_path, element_type, is_table, embedding_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        version_id,
                        ch.chunk_index,
                        ch.text,
                        norm_txt,
                        ch.char_start,
                        ch.char_end,
                        ch.page_number,
                        ch.section_title,
                        ch.section_id,
                        ch.section_path,
                        ch.element_type,
                        1 if ch.is_table else 0,
                        emb_json,
                    ),
                )
                chunk_id = int(cur.lastrowid)
                cur.execute(
                    """
                    INSERT INTO chunks_fts (rowid, text, normalized_text, file_name, section_title)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        chunk_id,
                        ch.text,
                        norm_txt,
                        record.name,
                        ch.section_path or ch.section_title or "",
                    ),
                )

            if cells:
                cur.executemany(
                    """
                    INSERT INTO cells (
                        doc_id, version_id, sheet_name, cell_address, row_index, col_index,
                        raw_value, data_type, column_header, formula, cached_value
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            doc_id,
                            version_id,
                            cell.sheet_name,
                            cell.cell_address,
                            cell.row_index,
                            cell.col_index,
                            cell.raw_value,
                            cell.data_type,
                            cell.column_header,
                            cell.formula,
                            cell.cached_value,
                        )
                        for cell in cells
                    ],
                )

        self._conn.commit()
        return doc_id

    def search_fts5(self, query: str, top_k: int = 10) -> list[SearchHit]:
        """SQLite FTS5 üzerinde hem orijinal hem Türkçe normalize edilmiş sorguyla arama yapar."""
        stopwords = {
            "nedir", "kimdir", "kim", "kime", "kimi", "kimin", "bana", "bize",
            "bilgisi", "bilgileri", "bilgilerini", "ver", "verir", "verin",
            "misin", "musun", "neler", "nelerdir", "listele", "goster", "bul", "getir",
            "anlat", "ozetle", "acikla", "hakkinda", "ilgili",
            "kactir", "kac", "ne", "kadar", "olarak", "gore", "olan",
            "hangi", "nasil", "icin", "ile", "ve", "veya", "bu", "bir", "mi", "mu", "midir",
            "nolu", "numarali", "deneyi", "sonucu", "projesinde", "projesinin", "bolge",
            "miktar", "miktari", "toplam", "oran", "orani", "tablosunda", "sozlesmesinde",
        }
        # Tireli kodları (örn. IZM-2024-101, SPT-N30, PER-1001) tek parça olarak yakala
        raw_tokens = re.findall(r"[a-zA-Z0-9çğıöşüÇĞİÖŞÜ]+(?:-[a-zA-Z0-9çğıöşüÇĞİÖŞÜ]+)*", query)
        if not raw_tokens:
            return []

        fts_terms: list[str] = []
        and_groups: list[str] = []
        non_digit_norms: list[str] = []
        for t in raw_tokens:
            norm_t = normalize_turkish(t)
            if len(norm_t) < 2 or norm_t in stopwords:
                continue
            if "-" in t:
                variants = [f'"{t}"']
                if norm_t != t.lower():
                    variants.append(f'"{norm_t}"')
                fts_terms.extend(variants)
                and_groups.append(f"({' OR '.join(variants)})")
                non_digit_norms.append(norm_t)
            elif norm_t.isdigit():
                if len(norm_t) >= 3:
                    fts_terms.append(f'"{norm_t}"')
                    and_groups.append(f'"{norm_t}"')
            else:
                non_digit_norms.append(norm_t)
                variants = [f'"{t}"*']
                if norm_t != t.lower():
                    variants.append(f'"{norm_t}"*')
                fts_terms.extend(variants)
                and_groups.append(f"({' OR '.join(variants)})")

        if not fts_terms:
            return []

        cur = self._conn.cursor()
        candidate_rows: list[tuple[sqlite3.Row, float]] = []
        seen_chunk_ids: set[int] = set()

        def _fetch_fts(expr: str, limit_n: int, extra_boost: float = 0.0) -> None:
            try:
                rows = cur.execute(
                    """
                    SELECT
                        c.id AS chunk_id,
                        c.doc_id,
                        c.chunk_index,
                        c.text,
                        c.normalized_text,
                        c.page_number,
                        c.section_title,
                        c.section_id,
                        d.file_path,
                        d.file_name,
                        bm25(chunks_fts) AS raw_bm25
                    FROM chunks_fts
                    JOIN chunks c ON chunks_fts.rowid = c.id
                    JOIN documents d ON c.doc_id = d.id
                    WHERE chunks_fts MATCH ? AND d.is_indexed = 1 AND d.is_deleted = 0
                      AND c.version_id IN (SELECT id FROM document_versions WHERE is_active=1)
                    ORDER BY raw_bm25 ASC
                    LIMIT ?
                    """,
                    (expr, limit_n),
                ).fetchall()
            except sqlite3.OperationalError:
                return
            for r in rows:
                cid = int(r["chunk_id"])
                if cid not in seen_chunk_ids:
                    seen_chunk_ids.add(cid)
                    candidate_rows.append((r, extra_boost))

        # 1) Tüm anlamlı terimleri içeren AND eşleşmesi varsa önce onları çek
        if len(and_groups) >= 2:
            _fetch_fts(" AND ".join(and_groups), max(top_k, 15), extra_boost=0.25)

        # 2) Genel OR eşleşmesi
        or_limit = top_k * 3 if len(non_digit_norms) >= 2 else top_k
        _fetch_fts(" OR ".join(fts_terms), or_limit, extra_boost=0.0)

        # 3) Dosya adı sorgu terimlerini taşıyan indekslenmiş belgelerin temsilci parçalarını da ekle
        # (Örn: PDF tablosu "Adı: ALİ" ve "Soyadı: YOLDAŞ"ı ayrı parçalara böldüğünde dosya adı ikisini birden taşır)
        core_tokens = list(dict.fromkeys(non_digit_norms))
        if core_tokens:
            doc_rows = cur.execute(
                "SELECT id, file_name FROM documents WHERE is_indexed = 1 AND is_deleted = 0"
            ).fetchall()
            matched_doc_ids: list[tuple[int, int]] = []
            for dr in doc_rows:
                fn_norm = normalize_turkish(str(dr["file_name"] or "").lower())
                fn_words = set(re.findall(r"[a-z0-9]+", fn_norm))
                fn_hits = sum(
                    1
                    for tok in core_tokens
                    if (tok in fn_words)
                    or ("-" in tok and tok in fn_norm)
                    or (len(tok) >= 5 and any(w.startswith(tok[:5]) for w in fn_words))
                )
                if len(core_tokens) >= 2:
                    if fn_hits >= min(len(core_tokens), 2):
                        matched_doc_ids.append((fn_hits, int(dr["id"])))
                elif fn_hits >= 1:
                    matched_doc_ids.append((fn_hits, int(dr["id"])))

            matched_doc_ids.sort(key=lambda x: x[0], reverse=True)
            for fn_hits, did in matched_doc_ids[: min(top_k, 10)]:
                d_chunks = cur.execute(
                    """
                    SELECT
                        c.id AS chunk_id,
                        c.doc_id,
                        c.chunk_index,
                        c.text,
                        c.normalized_text,
                        c.page_number,
                        c.section_title,
                        c.section_id,
                        d.file_path,
                        d.file_name,
                        -2.0 AS raw_bm25
                    FROM chunks c
                    JOIN documents d ON c.doc_id = d.id
                    WHERE c.doc_id = ? AND d.is_deleted = 0
                      AND c.version_id IN (SELECT id FROM document_versions WHERE is_active=1)
                    ORDER BY c.chunk_index ASC
                    LIMIT 30
                    """,
                    (did,),
                ).fetchall()
                scored_d: list[tuple[tuple[int, int], sqlite3.Row]] = []
                for r in d_chunks:
                    cid = int(r["chunk_id"])
                    if cid in seen_chunk_ids:
                        continue
                    r_norm = str(r["normalized_text"] or "")
                    r_words = set(re.findall(r"[a-z0-9]+", r_norm))
                    tok_in_chunk = sum(
                        1
                        for tok in core_tokens
                        if (tok in r_words) or (len(tok) >= 5 and any(w.startswith(tok[:5]) for w in r_words))
                    )
                    text_len = min(len(str(r["text"] or "").strip()), 400)
                    scored_d.append(((tok_in_chunk, text_len), r))
                scored_d.sort(key=lambda x: x[0], reverse=True)
                for (tok_in_chunk, _), r in scored_d[:3]:
                    cid = int(r["chunk_id"])
                    seen_chunk_ids.add(cid)
                    boost = (0.32 if tok_in_chunk > 0 else 0.18) + 0.08 * fn_hits
                    candidate_rows.append((r, boost))

        if not candidate_rows:
            return []

        scored_hits: list[tuple[float, SearchHit]] = []
        for idx, (row, extra_boost) in enumerate(candidate_rows):
            fn_norm = normalize_turkish(str(row["file_name"] or "").lower())
            body_norm = str(row["normalized_text"] or "")
            row_norm = f"{body_norm} {fn_norm}"
            row_words = set(re.findall(r"[a-z0-9]+", row_norm))

            matched_count = 0
            for tok in core_tokens:
                if (
                    (tok in row_words)
                    or ("-" in tok and tok in row_norm)
                    or (len(tok) >= 5 and any(w.startswith(tok[:5]) for w in row_words))
                ):
                    matched_count += 1

            if len(core_tokens) >= 3 and matched_count == 0:
                continue

            cov_ratio = (matched_count / len(core_tokens)) if core_tokens else 1.0
            rank = idx + 1
            base = 1.0 / (rank + 10.0) + abs(float(row["raw_bm25"])) * 0.01
            score = round(base + extra_boost + (cov_ratio * 0.45 if len(core_tokens) >= 2 else 0.0), 6)
            scored_hits.append((
                score,
                SearchHit(
                    doc_id=int(row["doc_id"]),
                    file_path=str(row["file_path"]),
                    file_name=str(row["file_name"]),
                    chunk_id=int(row["chunk_id"]),
                    chunk_index=int(row["chunk_index"]),
                    score=score,
                    search_source="fts5",
                    snippet=str(row["text"])[:1500],
                    page_number=row["page_number"],
                    section_title=row["section_title"],
                    section_id=row["section_id"],
                ),
            ))

        scored_hits.sort(key=lambda x: x[0], reverse=True)
        return [hit for _, hit in scored_hits[:top_k]]

    def get_all_indexed_chunks_with_embeddings(self) -> list[dict[str, Any]]:
        cur = self._conn.cursor()
        rows = cur.execute(
            """
            SELECT
                c.id AS chunk_id,
                c.doc_id,
                c.version_id,
                c.chunk_index,
                c.text,
                c.page_number,
                c.section_id,
                c.section_title,
                c.embedding_json,
                d.file_path,
                d.file_name,
                d.confidentiality
            FROM chunks c
            JOIN documents d ON c.doc_id = d.id
            WHERE d.is_indexed = 1 AND d.is_deleted = 0
              AND c.version_id IN (SELECT id FROM document_versions WHERE is_active=1)
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def get_document_by_id(self, doc_id: int) -> Optional[dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return dict(row) if row else None

    def get_sections_by_doc_id(self, doc_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM sections WHERE doc_id = ? AND version_id IN (SELECT id FROM document_versions WHERE is_active=1) ORDER BY id ASC",
            (doc_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_active_document_version(self, doc_id: int) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM document_versions WHERE doc_id = ? AND is_active = 1 ORDER BY version_number DESC LIMIT 1",
            (doc_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_chunks_for_section(self, doc_id: int, section_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE doc_id = ? AND section_id = ? AND version_id IN (SELECT id FROM document_versions WHERE is_active=1) ORDER BY chunk_index ASC",
            (doc_id, section_id),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_cells_by_doc_id(
        self,
        doc_id: int,
        sheet_name: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Belgeye ait hücre kayıtlarını ve koordinatlarını getirir."""
        cur = self._conn.cursor()
        if sheet_name:
            rows = cur.execute(
                "SELECT * FROM cells WHERE doc_id = ? AND sheet_name = ? AND version_id IN (SELECT id FROM document_versions WHERE is_active=1) ORDER BY row_index ASC, col_index ASC",
                (doc_id, sheet_name),
            ).fetchall()
        else:
            rows = cur.execute(
                "SELECT * FROM cells WHERE doc_id = ? AND version_id IN (SELECT id FROM document_versions WHERE is_active=1) ORDER BY sheet_name ASC, row_index ASC, col_index ASC",
                (doc_id,),
            ).fetchall()
        return [dict(r) for r in rows]


    def save_section_profile(
        self,
        card: SectionProfileCard,
        embedding: Optional[list[float]] = None,
    ) -> int:
        """Seviye 2 Bölüm Anlam Kartını (`section_profiles`) kaydeder."""
        cur = self._conn.cursor()
        norm_sum = normalize_turkish(f"{card.section_path} {card.summary} {' '.join(card.key_concepts)}")
        emb_json = json.dumps(embedding) if embedding else None
        cur.execute(
            """
            INSERT INTO section_profiles (
                doc_id, version_id, index_version_id, section_db_id,
                section_id, section_title, section_path,
                page_start, page_end, char_start, char_end,
                summary, normalized_summary,
                key_concepts_json, key_amounts_json, key_dates_json,
                exceptions_notes_json, source_chunk_ids_json,
                embedding_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                card.doc_id,
                card.version_id,
                card.index_version_id,
                card.section_db_id,
                card.section_id,
                card.section_title,
                card.section_path,
                card.page_start,
                card.page_end,
                card.char_start,
                card.char_end,
                card.summary,
                norm_sum,
                json.dumps(card.key_concepts, ensure_ascii=False),
                json.dumps(card.key_amounts, ensure_ascii=False),
                json.dumps(card.key_dates, ensure_ascii=False),
                json.dumps(card.exceptions_and_notes, ensure_ascii=False),
                json.dumps(card.source_chunk_ids),
                emb_json,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def save_document_profile(
        self,
        card: DocumentProfileCard,
        embedding: Optional[list[float]] = None,
    ) -> int:
        """Seviye 1 Belge Anlam Kartını (`document_profiles`) kaydeder."""
        cur = self._conn.cursor()
        norm_sum = normalize_turkish(
            f"{card.subject} {card.purpose} {card.scope} {card.overall_summary} "
            f"{' '.join(card.key_entities)} {' '.join(card.related_project_codes)}"
        )
        emb_json = json.dumps(embedding) if embedding else None
        cur.execute(
            """
            INSERT INTO document_profiles (
                doc_id, version_id, index_version_id,
                document_type, subject, purpose, scope,
                overall_summary, normalized_summary,
                key_entities_json, related_project_codes_json,
                section_map_json, section_profile_ids_json,
                embedding_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                card.doc_id,
                card.version_id,
                card.index_version_id,
                card.document_type,
                card.subject,
                card.purpose,
                card.scope,
                card.overall_summary,
                norm_sum,
                json.dumps(card.key_entities, ensure_ascii=False),
                json.dumps(card.related_project_codes, ensure_ascii=False),
                json.dumps(card.section_map, ensure_ascii=False),
                json.dumps(card.section_profile_ids),
                emb_json,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def get_all_document_profiles(self) -> list[DocumentProfileCard]:
        """Tüm kayıtlı Seviye 1 Belge Anlam Kartlarını çeker."""
        cur = self._conn.cursor()
        rows = cur.execute("SELECT p.* FROM document_profiles p JOIN document_versions v ON v.id=p.version_id WHERE v.is_active=1 ORDER BY p.id ASC").fetchall()
        profiles: list[DocumentProfileCard] = []
        for r in rows:
            profiles.append(
                DocumentProfileCard(
                    id=int(r["id"]), analysis_state=r["analysis_state"],
                    doc_id=int(r["doc_id"]),
                    version_id=int(r["version_id"]),
                    index_version_id=int(r["index_version_id"]),
                    document_type=str(r["document_type"] or ""),
                    subject=str(r["subject"] or ""),
                    purpose=str(r["purpose"] or ""),
                    scope=str(r["scope"] or ""),
                    overall_summary=str(r["overall_summary"] or ""),
                    key_entities=json.loads(r["key_entities_json"] or "[]"),
                    related_project_codes=json.loads(r["related_project_codes_json"] or "[]"),
                    section_map=json.loads(r["section_map_json"] or "[]"),
                    section_profile_ids=json.loads(r["section_profile_ids_json"] or "[]"),
                )
            )
        return profiles

    def get_all_section_profiles(self) -> list[SectionProfileCard]:
        """Tüm kayıtlı Seviye 2 Bölüm Anlam Kartlarını çeker."""
        cur = self._conn.cursor()
        rows = cur.execute("SELECT p.* FROM section_profiles p JOIN document_versions v ON v.id=p.version_id WHERE v.is_active=1 ORDER BY p.id ASC").fetchall()
        cards: list[SectionProfileCard] = []
        for r in rows:
            cards.append(
                SectionProfileCard(
                    id=int(r["id"]), analysis_state=r["analysis_state"],
                    doc_id=int(r["doc_id"]),
                    version_id=int(r["version_id"]),
                    index_version_id=int(r["index_version_id"]),
                    section_db_id=int(r["section_db_id"]),
                    section_id=str(r["section_id"] or ""),
                    section_title=str(r["section_title"] or ""),
                    section_path=str(r["section_path"] or ""),
                    page_start=int(r["page_start"] or 1),
                    page_end=int(r["page_end"] or 1),
                    char_start=int(r["char_start"] or 0),
                    char_end=int(r["char_end"] or 0),
                    summary=str(r["summary"] or ""),
                    key_concepts=json.loads(r["key_concepts_json"] or "[]"),
                    key_amounts=json.loads(r["key_amounts_json"] or "[]"),
                    key_dates=json.loads(r["key_dates_json"] or "[]"),
                    exceptions_and_notes=json.loads(r["exceptions_notes_json"] or "[]"),
                    source_chunk_ids=json.loads(r["source_chunk_ids_json"] or "[]"),
                )
            )
        return cards

    def _ensure_profile_search_indexes(self) -> None:
        """Transactional, one-time backfill; triggers keep cards searchable thereafter."""
        fields = {
            "document_profiles": ["subject", "purpose", "scope", "overall_summary", "key_entities_json", "related_project_codes_json"],
            "section_profiles": ["section_title", "section_path", "summary", "key_concepts_json", "key_amounts_json", "key_dates_json"],
        }
        with self.atomic():
            for table, columns in fields.items():
                fts = table + "_fts"
                exists = self._conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (fts,)).fetchone()
                self._conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {fts} USING fts5(text)")
                def expression(prefix):
                    expr = " || ' ' || ".join(f"coalesce({prefix}.{col}, '')" for col in columns)
                    expr += f" || ' ' || coalesce((SELECT file_name FROM documents WHERE id={prefix}.doc_id), '')"
                    expr = f"({expr})"
                    for a, b in zip("çğıöşüÇĞİÖŞÜâîûÂÎÛ", "cgiosuCGIOSUaiuAIU"):
                        expr = f"replace({expr}, '{a}', '{b}')"
                    return f"lower({expr})"
                if not exists:
                    self._conn.execute(f"INSERT INTO {fts}(rowid,text) SELECT p.id,{expression('p')} FROM {table} p")
                self._conn.execute(f"CREATE TRIGGER IF NOT EXISTS {fts}_ai AFTER INSERT ON {table} BEGIN INSERT INTO {fts}(rowid,text) VALUES(new.id,{expression('new')}); END")
                self._conn.execute(f"CREATE TRIGGER IF NOT EXISTS {fts}_au AFTER UPDATE ON {table} BEGIN DELETE FROM {fts} WHERE rowid=old.id; INSERT INTO {fts}(rowid,text) VALUES(new.id,{expression('new')}); END")
                self._conn.execute(f"CREATE TRIGGER IF NOT EXISTS {fts}_ad AFTER DELETE ON {table} BEGIN DELETE FROM {fts} WHERE rowid=old.id; END")
                self._conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_version ON {table}(version_id)")

    def get_profile_candidates(self, level: int, query: str, vector_ids=(), limit: int = 100, small_fallback: bool = False):
        table = {1: "document_profiles", 2: "section_profiles"}[level]
        fts = table + "_fts"
        limit = max(1, min(int(limit), 400))
        terms = re.findall(r"[a-z0-9]+", normalize_turkish(query))[:32]
        ids = list(dict.fromkeys(int(i) for i in vector_ids))[:limit]
        if terms:
            match = " OR ".join('"' + term + '"*' for term in terms)
            rows = self._conn.execute(f"""
                SELECT p.id FROM {fts} JOIN {table} p ON p.id={fts}.rowid
                JOIN document_versions v ON v.id=p.version_id JOIN documents d ON d.id=p.doc_id
                WHERE {fts} MATCH ? AND v.is_active=1 AND d.is_deleted=0
                ORDER BY {fts}.rank LIMIT ?
            """, (match, limit)).fetchall()
            ids = list(dict.fromkeys(ids + [int(r[0]) for r in rows]))
        base = f"SELECT p.*,d.file_path,d.file_name,d.confidentiality FROM {table} p JOIN document_versions v ON v.id=p.version_id JOIN documents d ON d.id=p.doc_id WHERE v.is_active=1 AND d.is_deleted=0"
        if small_fallback:
            # Compatibility for small/offline pilots; never load a large archive.
            rows = self._conn.execute(base + " ORDER BY p.id LIMIT 513").fetchall()
            if len(rows) <= 512:
                return [dict(r) for r in rows]
        if not ids:
            return []
        rows = self._conn.execute(base + " AND p.id IN (" + ','.join('?' for _ in ids) + ")", ids).fetchall()
        return [dict(r) for r in rows]

    def get_active_document_profile_rows(self) -> list[dict[str, Any]]:
        """Aktif belge anlam kartlarını ham satır ve embedding_json bilgisiyle çeker."""
        rows = self._conn.execute(
            """
            SELECT p.*, d.file_path, d.file_name, d.confidentiality
            FROM document_profiles p
            JOIN document_versions v ON v.id = p.version_id
            JOIN documents d ON d.id = p.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0
            ORDER BY p.id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def get_active_section_profile_rows(self) -> list[dict[str, Any]]:
        """Aktif bölüm anlam kartlarını ham satır ve embedding_json bilgisiyle çeker."""
        rows = self._conn.execute(
            """
            SELECT p.*, d.file_path, d.file_name, d.confidentiality
            FROM section_profiles p
            JOIN document_versions v ON v.id = p.version_id
            JOIN documents d ON d.id = p.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0
            ORDER BY p.id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def update_embeddings_batch(self, table: str, pairs: list[tuple[int, list[float]]]) -> int:
        """Seçilen tabloda (chunks / section_profiles / document_profiles) embedding_json alanlarını toplu günceller."""
        if table not in {"chunks", "section_profiles", "document_profiles"}:
            raise ValueError(f"Geçersiz vektör tablosu: {table}")
        if not pairs:
            return 0
        payload = [(json.dumps(vec), int(row_id)) for row_id, vec in pairs]
        with self.atomic():
            self._conn.executemany(f"UPDATE {table} SET embedding_json = ? WHERE id = ?", payload)
        return len(payload)

    def save_extracted_fact(self, fact: ExtractedFactRecord) -> int:
        """Kaynaklı bilgi ve varlık adayını (`extracted_facts`) kaydeder."""
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT INTO extracted_facts (
                doc_id, version_id, section_db_id, chunk_id,
                fact_type, fact_key, fact_value, unit,
                page_number, char_start, char_end,
                evidence_quote, confidence, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fact.doc_id,
                fact.version_id,
                fact.section_db_id,
                fact.chunk_id,
                fact.fact_type.value,
                fact.fact_key,
                fact.fact_value,
                fact.unit,
                fact.page_number,
                fact.char_start,
                fact.char_end,
                fact.evidence_quote,
                fact.confidence,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def enqueue_processing_job(self, job: ProcessingJobRecord) -> int:
        """Kalıcı iş kuyruğuna (`processing_jobs`) yeni görev ekler veya mevcut görevi döner."""
        cur = self._conn.cursor()
        existing = cur.execute(
            """
            SELECT id FROM processing_jobs
            WHERE doc_id = ? AND version_id = ? AND index_version_id = ?
              AND COALESCE(section_db_id, -1) = COALESCE(?, -1) AND job_type = ?
            """,
            (job.doc_id, job.version_id, job.index_version_id, job.section_db_id, job.job_type.value),
        ).fetchone()
        if existing:
            return int(existing["id"])

        cur.execute(
            """
            INSERT INTO processing_jobs (
                doc_id, version_id, index_version_id, section_db_id,
                job_type, status, attempt_count, max_retries,
                error_message, started_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job.doc_id,
                job.version_id,
                job.index_version_id,
                job.section_db_id,
                job.job_type.value,
                job.status.value,
                job.attempt_count,
                job.max_retries,
                job.error_message,
                job.started_at,
                job.completed_at,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def update_job_status(
        self,
        job_id: int,
        status: JobStatus,
        error_message: Optional[str] = None,
        increment_attempt: bool = False,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        cur = self._conn.cursor()
        if increment_attempt:
            cur.execute(
                """
                UPDATE processing_jobs
                SET status = ?, attempt_count = attempt_count + 1,
                    error_message = ?,
                    started_at = COALESCE(started_at, ?),
                    completed_at = CASE WHEN ? IN ('completed', 'failed', 'skipped') THEN ? ELSE completed_at END
                WHERE id = ?
                """,
                (status.value, error_message, now_iso, status.value, now_iso, job_id),
            )
        else:
            cur.execute(
                """
                UPDATE processing_jobs
                SET status = ?, error_message = ?,
                    completed_at = CASE WHEN ? IN ('completed', 'failed', 'skipped') THEN ? ELSE completed_at END
                WHERE id = ?
                """,
                (status.value, error_message, status.value, now_iso, job_id),
            )
        self._conn.commit()

    def get_pending_jobs(
        self,
        limit: int = 50,
        job_types: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        """Bekleyen veya yeniden denenebilir (attempt_count < max_retries) görevleri çeker."""
        cur = self._conn.cursor()
        params: list[Any] = []
        type_clause = ""
        if job_types is not None:
            clean_types = [str(t) for t in job_types if t]
            if not clean_types:
                return []
            placeholders = ",".join("?" for _ in clean_types)
            type_clause = f" AND job_type IN ({placeholders})"
            params.extend(clean_types)
        params.append(limit)
        rows = cur.execute(
            f"""
            SELECT * FROM processing_jobs AS j
            WHERE status IN ('pending', 'failed') AND attempt_count < max_retries
              AND version_id IN (SELECT v.id FROM document_versions v JOIN documents d ON d.id=v.doc_id WHERE v.is_active=1 AND d.is_deleted=0)
              AND (job_type != 'document_profile' OR NOT EXISTS (
                  SELECT 1 FROM processing_jobs child
                  WHERE child.doc_id=j.doc_id AND child.version_id=j.version_id
                    AND child.index_version_id=j.index_version_id
                    AND child.job_type='section_profile' AND child.status!='completed'
              ))
              {type_clause}
            ORDER BY CASE job_type WHEN 'section_profile' THEN 0 ELSE 1 END, id ASC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_job_counts(self, active_only: bool = False) -> dict[str, int]:
        cur = self._conn.cursor()
        scope = "WHERE version_id IN (SELECT v.id FROM document_versions v JOIN documents d ON d.id=v.doc_id WHERE v.is_active=1 AND d.is_deleted=0)" if active_only else ""
        rows = cur.execute(
            f"SELECT status, COUNT(*) AS cnt FROM processing_jobs {scope} GROUP BY status"
        ).fetchall()
        counts = {"pending": 0, "running": 0, "completed": 0, "failed": 0, "skipped": 0}
        for r in rows:
            counts[r["status"]] = int(r["cnt"])
        return counts

    def get_job_counts_by_type(self, active_only: bool = True) -> dict[str, dict[str, int]]:
        cur = self._conn.cursor()
        scope = "WHERE version_id IN (SELECT v.id FROM document_versions v JOIN documents d ON d.id=v.doc_id WHERE v.is_active=1 AND d.is_deleted=0)" if active_only else ""
        rows = cur.execute(
            f"SELECT job_type, status, COUNT(*) AS cnt FROM processing_jobs {scope} GROUP BY job_type, status"
        ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            jt = str(r["job_type"])
            bucket = out.setdefault(jt, {"pending": 0, "running": 0, "completed": 0, "failed": 0, "skipped": 0})
            bucket[str(r["status"])] = int(r["cnt"])
        return out

    def record_migration_ledger(
        self,
        migration_id: str,
        stage_name: str,
        status: str,
        index_version_tag: str,
        llm_model: str,
        embedding_model: str,
        chunking_strategy: str,
        prompt_template_version: str,
        pipeline_version: str,
        data_snapshot_id: Optional[str] = None,
        data_snapshot_sha256: Optional[str] = None,
        manifest_path: Optional[str] = None,
        llm_digest: Optional[str] = None,
        embedding_dim: Optional[int] = None,
        scope_summary: Optional[dict[str, Any]] = None,
        rollback_plan: Optional[list[str]] = None,
        notes: Optional[str] = None,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        scope_json = json.dumps(scope_summary or {}, ensure_ascii=False)
        rollback_json = json.dumps(rollback_plan or [], ensure_ascii=False)
        with self._write_lock:
            self._conn.execute(
                """
                INSERT INTO migration_ledger (
                    migration_id, stage_name, status, data_snapshot_id, data_snapshot_sha256,
                    manifest_path, index_version_tag, llm_model, llm_digest, embedding_model,
                    embedding_dim, chunking_strategy, prompt_template_version, pipeline_version,
                    scope_summary_json, rollback_plan_json, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(migration_id) DO UPDATE SET
                    stage_name=excluded.stage_name,
                    status=excluded.status,
                    data_snapshot_id=COALESCE(excluded.data_snapshot_id, migration_ledger.data_snapshot_id),
                    data_snapshot_sha256=COALESCE(excluded.data_snapshot_sha256, migration_ledger.data_snapshot_sha256),
                    manifest_path=COALESCE(excluded.manifest_path, migration_ledger.manifest_path),
                    llm_digest=COALESCE(excluded.llm_digest, migration_ledger.llm_digest),
                    embedding_dim=COALESCE(excluded.embedding_dim, migration_ledger.embedding_dim),
                    scope_summary_json=excluded.scope_summary_json,
                    rollback_plan_json=excluded.rollback_plan_json,
                    notes=COALESCE(excluded.notes, migration_ledger.notes),
                    updated_at=excluded.updated_at
                """,
                (
                    migration_id,
                    stage_name,
                    status,
                    data_snapshot_id,
                    data_snapshot_sha256,
                    manifest_path,
                    index_version_tag,
                    llm_model,
                    llm_digest,
                    embedding_model,
                    embedding_dim,
                    chunking_strategy,
                    prompt_template_version,
                    pipeline_version,
                    scope_json,
                    rollback_json,
                    notes,
                    now,
                    now,
                ),
            )
            self._conn.commit()
        rows = self.list_migration_ledger(limit=100)
        return next((r for r in rows if r["migration_id"] == migration_id), {})

    def list_migration_ledger(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM migration_ledger ORDER BY id DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["scope_summary"] = self._json_loads_dict(d.pop("scope_summary_json", "{}"))
            d["rollback_plan"] = self._json_loads_list(d.pop("rollback_plan_json", "[]"))
            out.append(d)
        return out

    def trace_from_section_profile(self, section_profile_id: int) -> Optional[SourceTraceabilityChain]:
        """Faz 2 Tamamlanma Kriteri: Bölüm anlam kartından (Seviye 2) orijinal dosyaya, sayfaya ve parçaya (Seviye 3) geri döner."""
        cur = self._conn.cursor()
        row = cur.execute(
            """
            SELECT sp.*, d.file_path, d.file_name, dv.sha256, dv.version_number
            FROM section_profiles sp
            JOIN documents d ON sp.doc_id = d.id
            JOIN document_versions dv ON sp.version_id = dv.id
            WHERE sp.id = ?
            """,
            (section_profile_id,),
        ).fetchone()
        if not row:
            return None

        chunk_ids: list[int] = json.loads(row["source_chunk_ids_json"] or "[]")
        chunks_data: list[dict[str, Any]] = []
        if chunk_ids:
            placeholders = ",".join("?" for _ in chunk_ids)
            c_rows = cur.execute(
                f"SELECT id, chunk_index, page_number, char_start, char_end, section_id, section_path, text FROM chunks WHERE id IN ({placeholders}) ORDER BY chunk_index ASC",
                tuple(chunk_ids),
            ).fetchall()
            chunks_data = [dict(r) for r in c_rows]

        return SourceTraceabilityChain(
            level=2,
            card_or_fact_id=int(row["id"]),
            doc_id=int(row["doc_id"]),
            file_path=str(row["file_path"]),
            file_name=str(row["file_name"]),
            sha256=row["sha256"],
            version_number=int(row["version_number"]),
            page_start=int(row["page_start"]),
            page_end=int(row["page_end"]),
            char_start=int(row["char_start"]),
            char_end=int(row["char_end"]),
            section_id=str(row["section_id"]),
            section_path=str(row["section_path"]),
            source_chunks=chunks_data,
        )

    def trace_from_document_profile(self, doc_profile_id: int) -> Optional[SourceTraceabilityChain]:
        """Faz 2 Tamamlanma Kriteri: Belge anlam kartından (Seviye 1) bölüm anlam kartları üzerinden orijinal dosyaya, sayfalara ve tüm parçalara geri döner."""
        cur = self._conn.cursor()
        row = cur.execute(
            """
            SELECT dp.*, d.file_path, d.file_name, d.page_or_sheet_count, dv.sha256, dv.version_number
            FROM document_profiles dp
            JOIN documents d ON dp.doc_id = d.id
            JOIN document_versions dv ON dp.version_id = dv.id
            WHERE dp.id = ?
            """,
            (doc_profile_id,),
        ).fetchone()
        if not row:
            return None

        doc_id = int(row["doc_id"])
        c_rows = cur.execute(
            "SELECT id, chunk_index, page_number, char_start, char_end, section_id, section_path, text FROM chunks WHERE doc_id = ? AND version_id=? ORDER BY chunk_index ASC",
            (doc_id, row["version_id"]),
        ).fetchall()
        chunks_data = [dict(r) for r in c_rows]
        max_char = max((int(c["char_end"]) for c in chunks_data), default=0)

        return SourceTraceabilityChain(
            level=1,
            card_or_fact_id=int(row["id"]),
            doc_id=doc_id,
            file_path=str(row["file_path"]),
            file_name=str(row["file_name"]),
            sha256=row["sha256"],
            version_number=int(row["version_number"]),
            page_start=min((c["page_number"] for c in chunks_data if c["page_number"]), default=0),
            page_end=max((c["page_number"] for c in chunks_data if c["page_number"]), default=0),
            char_start=0,
            char_end=max_char,
            section_id="ROOT",
            section_path=str(row["subject"]),
            source_chunks=chunks_data,
        )

    def trace_from_extracted_fact(self, fact_id: int) -> Optional[SourceTraceabilityChain]:
        """Faz 2 Tamamlanma Kriteri: Çıkarılan kaynaklı bilgiden (`extracted_facts`) orijinal dosyaya, bölüme ve parçaya geri döner."""
        cur = self._conn.cursor()
        row = cur.execute(
            """
            SELECT ef.*, d.file_path, d.file_name, dv.sha256, dv.version_number,
                   s.section_id AS sec_code, s.section_path AS sec_path
            FROM extracted_facts ef
            JOIN documents d ON ef.doc_id = d.id
            JOIN document_versions dv ON ef.version_id = dv.id
            LEFT JOIN sections s ON ef.section_db_id = s.id
            WHERE ef.id = ?
            """,
            (fact_id,),
        ).fetchone()
        if not row:
            return None

        chunks_data: list[dict[str, Any]] = []
        if row["chunk_id"] is not None:
            c_row = cur.execute(
                "SELECT id, chunk_index, page_number, char_start, char_end, section_id, section_path, text FROM chunks WHERE id = ?",
                (int(row["chunk_id"]),),
            ).fetchone()
            if c_row:
                chunks_data.append(dict(c_row))

        return SourceTraceabilityChain(
            level=3,
            card_or_fact_id=int(row["id"]),
            doc_id=int(row["doc_id"]),
            file_path=str(row["file_path"]),
            file_name=str(row["file_name"]),
            sha256=row["sha256"],
            version_number=int(row["version_number"]),
            page_start=int(row["page_number"]),
            page_end=int(row["page_number"]),
            char_start=int(row["char_start"]),
            char_end=int(row["char_end"]),
            section_id=row["sec_code"],
            section_path=row["sec_path"],
            source_chunks=chunks_data,
        )

    def get_catalog_stats(self) -> dict[str, Any]:
        cur = self._conn.cursor()
        total_docs = cur.execute("SELECT COUNT(*) FROM documents WHERE is_deleted=0").fetchone()[0]
        indexed_docs = cur.execute("SELECT COUNT(*) FROM documents WHERE is_indexed = 1").fetchone()[0]
        unindexed_docs = total_docs - indexed_docs
        total_versions = cur.execute("SELECT COUNT(*) FROM document_versions").fetchone()[0]
        total_sections = cur.execute("SELECT COUNT(*) FROM sections").fetchone()[0]
        total_section_profiles = cur.execute("SELECT COUNT(*) FROM section_profiles").fetchone()[0]
        total_doc_profiles = cur.execute("SELECT COUNT(*) FROM document_profiles").fetchone()[0]
        total_facts = cur.execute("SELECT COUNT(*) FROM extracted_facts").fetchone()[0]
        total_jobs = cur.execute("SELECT COUNT(*) FROM processing_jobs").fetchone()[0]
        total_chunks = cur.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        total_cells = cur.execute("SELECT COUNT(*) FROM cells").fetchone()[0]
        total_relations = cur.execute("SELECT COUNT(*) FROM document_relations").fetchone()[0]
        by_status = {
            r["health_status"]: r["cnt"]
            for r in cur.execute(
                "SELECT health_status, COUNT(*) AS cnt FROM documents WHERE is_deleted=0 GROUP BY health_status"
            ).fetchall()
        }
        return {
            "total_documents": total_docs,
            "indexed_documents": indexed_docs,
            "unindexed_problematic_documents": unindexed_docs,
            "total_document_versions": total_versions,
            "total_sections": total_sections,
            "total_section_profiles": total_section_profiles,
            "total_document_profiles": total_doc_profiles,
            "total_extracted_facts": total_facts,
            "total_processing_jobs": total_jobs,
            "total_chunks": total_chunks,
            "total_cells": total_cells,
            "total_relations": total_relations,
            "active_chunks": cur.execute("SELECT count(*) FROM chunks WHERE version_id IN (SELECT id FROM document_versions WHERE is_active=1)").fetchone()[0],
            "active_cells": cur.execute("SELECT count(*) FROM cells WHERE version_id IN (SELECT id FROM document_versions WHERE is_active=1)").fetchone()[0],
            "by_health_status": by_status,
        }

    def save_evaluation_report(self, report: BaselineQualityReport) -> int:
        cur = self._conn.cursor()
        payload = {
            "evaluated_at": report.evaluated_at,
            "total_questions": report.total_questions,
            "hit_rate_at_1": report.hit_rate_at_1,
            "hit_rate_at_5": report.hit_rate_at_5,
            "hit_rate_at_10": report.hit_rate_at_10,
            "mean_keyword_recall": report.mean_keyword_recall,
            "abstention_accuracy": report.abstention_accuracy,
            "mean_latency_ms": report.mean_latency_ms,
            "p95_latency_ms": report.p95_latency_ms,
            "by_category": report.by_category,
        }
        cur.execute(
            """
            INSERT INTO baseline_evaluations (
                evaluated_at, total_questions, hit_rate_at_1, hit_rate_at_5, hit_rate_at_10,
                mean_keyword_recall, abstention_accuracy, mean_latency_ms, p95_latency_ms, report_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                report.evaluated_at,
                report.total_questions,
                report.hit_rate_at_1,
                report.hit_rate_at_5,
                report.hit_rate_at_10,
                report.mean_keyword_recall,
                report.abstention_accuracy,
                report.mean_latency_ms,
                report.p95_latency_ms,
                json.dumps(payload, ensure_ascii=False),
            ),
        )
    def clear_outgoing_relations(self, source_doc_id: int) -> int:
        """Faz 7: Belgenin mevcut giden ilişkilerini yeniden oluşturma öncesinde temizler."""
        cur = self._conn.cursor()
        cur.execute("DELETE FROM document_relations WHERE source_doc_id = ?", (source_doc_id,))
        self._conn.commit()
        return cur.rowcount

    def save_document_relation(self, rel: DocumentRelationRecord) -> int:
        """Faz 7: Belgeler arası ilişki kaydeder (`document_relations`)."""
        cur = self._conn.cursor()
        cur.execute(
            """
            INSERT INTO document_relations (
                source_doc_id, target_doc_id, relation_type, relation_key,
                confidence, evidence_quote, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rel.source_doc_id,
                rel.target_doc_id,
                rel.relation_type.value,
                rel.relation_key,
                rel.confidence,
                rel.evidence_quote,
                json.dumps(rel.metadata, ensure_ascii=False),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def get_relations_by_project_code(self, project_code: str) -> list[dict[str, Any]]:
        """Belirli bir proje koduna (örn. IZM-2024-101) bağlı tüm ilişkileri ve belgeleri çeker."""
        cur = self._conn.cursor()
        rows = cur.execute(
            """
            SELECT dr.*, d1.file_name AS source_name, d1.file_path AS source_path,
                   d2.file_name AS target_name, d2.file_path AS target_path
            FROM document_relations dr
            JOIN documents d1 ON dr.source_doc_id = d1.id
            LEFT JOIN documents d2 ON dr.target_doc_id = d2.id
            WHERE dr.relation_key = ?
            ORDER BY dr.id ASC
            """,
            (project_code,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_relations_for_doc(self, doc_id: int) -> list[dict[str, Any]]:
        """Bir belgenin kaynak veya hedef olduğu tüm ilişkileri çeker."""
        cur = self._conn.cursor()
        rows = cur.execute(
            """
            SELECT dr.*, d1.file_name AS source_name, d2.file_name AS target_name
            FROM document_relations dr
            JOIN documents d1 ON dr.source_doc_id = d1.id
            LEFT JOIN documents d2 ON dr.target_doc_id = d2.id
            WHERE dr.source_doc_id = ? OR dr.target_doc_id = ?
            ORDER BY dr.id ASC
            """,
            (doc_id, doc_id),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_all_relations(self) -> list[dict[str, Any]]:
        """Tüm kayıtlı belge ilişkilerini çeker."""
        cur = self._conn.cursor()
        rows = cur.execute("SELECT * FROM document_relations ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    # =========================================================================
    # Faz 8: Doküman Yönetimi, Artımlı Güncelleme ve Yedekleme/Geri Yükleme
    # =========================================================================

    def get_all_documents(self) -> list[dict[str, Any]]:
        """Katalogdaki tüm belgeleri temel alanlarıyla döndürür."""
        cur = self._conn.cursor()
        rows = cur.execute(
            """
            SELECT id, file_path, file_name, extension, category, size_bytes,
                   sha256, modified_at, health_status, confidentiality, is_indexed, indexed_at
            FROM documents WHERE is_deleted=0
            ORDER BY id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def remove_document(self, doc_id: int) -> bool:
        """Hide a removed source from active search without destroying evidence history."""
        with self.atomic():
            cur = self._conn.cursor()
            if not cur.execute("SELECT id FROM documents WHERE id=? AND is_deleted=0", (doc_id,)).fetchone():
                return False
            for row in cur.execute("SELECT id FROM chunks WHERE doc_id=?", (doc_id,)).fetchall():
                cur.execute("DELETE FROM chunks_fts WHERE rowid=?", (row['id'],))
            cur.execute("UPDATE documents SET is_deleted=1,is_indexed=0 WHERE id=?", (doc_id,))
            cur.execute("UPDATE document_versions SET is_active=0 WHERE doc_id=?", (doc_id,))
            cur.execute("UPDATE processing_jobs SET status='skipped' WHERE doc_id=? AND status IN ('pending','failed')", (doc_id,))
            cur.execute("DELETE FROM document_relations WHERE source_doc_id=? OR target_doc_id=?", (doc_id,doc_id))
            return True

    def remove_document_by_path(self, file_path: str) -> bool:
        """Dosya yoluna göre belgeyi katalogdan siler."""
        cur = self._conn.cursor()
        row = cur.execute("SELECT id FROM documents WHERE file_path = ?", (file_path,)).fetchone()
        if not row:
            return False
        return self.remove_document(int(row["id"]))

    def backup_to_file(self, target_path: Path | str) -> str:
        """SQLite Online Backup API kullanarak atomik, kilitlenmesiz ve tutarlı bir anlık görüntü (snapshot) alır.

        Oluşturulan yedek dosyasının SHA-256 özetini döner.
        """
        dest_path = Path(target_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        backup_conn = sqlite3.connect(str(dest_path))
        try:
            self._conn.backup(backup_conn)
        finally:
            backup_conn.close()

        # SHA-256 doğrulaması hesapla
        hasher = hashlib.sha256()
        with dest_path.open("rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        return hasher.hexdigest()

    def restore_from_file(self, source_path: Path | str) -> bool:
        """Verilen SQLite snapshot dosyasından mevcut veritabanını atomik olarak geri yükler."""
        src_path = Path(source_path)
        if not src_path.exists():
            raise FileNotFoundError(f"Yedek dosyası bulunamadı: {src_path}")

        source_conn = sqlite3.connect(str(src_path))
        try:
            with self._write_lock:
                source_conn.backup(self._conn)
                self._conn.commit()
                self._init_schema()
            return True
        finally:
            source_conn.close()

    # =========================================================================
    # Kalıcı Sohbet Oturumları ve Mesaj Geçmişi
    # =========================================================================

    @staticmethod
    def _derive_chat_title(text: str) -> str:
        clean = " ".join((text or "").strip().split())
        if not clean:
            return "Yeni sohbet"
        return clean if len(clean) <= 64 else clean[:61].rstrip() + "…"

    @staticmethod
    def _json_loads_list(raw: Optional[str]) -> list[Any]:
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []

    @staticmethod
    def _json_loads_dict(raw: Optional[str]) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}

    def create_chat_session(
        self,
        session_id: Optional[str] = None,
        title: Optional[str] = None,
        mode: str = "assistant",
        model_name: Optional[str] = None,
    ) -> dict[str, Any]:
        sid = (session_id or "").strip() or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        clean_title = self._derive_chat_title(title or "") if title else "Yeni sohbet"
        clean_mode = (mode or "assistant").strip() or "assistant"
        with self._write_lock:
            existing = self._conn.execute("SELECT * FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
            if existing:
                row_dict = dict(existing)
                row_dict.setdefault("message_count", 0)
                row_dict.setdefault("preview", "")
                return row_dict
            self._conn.execute(
                """
                INSERT INTO chat_sessions (id, title, mode, model_name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sid, clean_title, clean_mode, model_name, now, now),
            )
            self._conn.commit()
        return {
            "id": sid,
            "title": clean_title,
            "mode": clean_mode,
            "model_name": model_name,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "preview": "",
        }

    def list_chat_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT s.id, s.title, s.mode, s.model_name, s.created_at, s.updated_at,
                   COUNT(m.id) AS message_count,
                   COALESCE((SELECT content FROM chat_messages lm WHERE lm.session_id = s.id ORDER BY lm.id DESC LIMIT 1), '') AS last_content
            FROM chat_sessions s
            LEFT JOIN chat_messages m ON m.session_id = s.id
            GROUP BY s.id
            ORDER BY s.updated_at DESC, s.rowid DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            preview = " ".join(str(d.pop("last_content", "") or "").split())
            d["preview"] = preview if len(preview) <= 90 else preview[:87].rstrip() + "…"
            items.append(d)
        return items

    def get_chat_session(self, session_id: str) -> Optional[dict[str, Any]]:
        sid = (session_id or "").strip()
        if not sid:
            return None
        row = self._conn.execute("SELECT * FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
        if not row:
            return None
        session = dict(row)
        msg_rows = self._conn.execute(
            "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
            (sid,),
        ).fetchall()
        messages: list[dict[str, Any]] = []
        for mr in msg_rows:
            mr_keys = mr.keys() if hasattr(mr, "keys") else ()
            messages.append(
                {
                    "id": mr["id"],
                    "session_id": mr["session_id"],
                    "role": mr["role"],
                    "content": mr["content"],
                    "mode": mr["mode"],
                    "meta": mr["meta"],
                    "provider_used": mr["provider_used"],
                    "thinking": mr["thinking"] or "",
                    "citations": self._json_loads_list(mr["citations_json"]),
                    "notes": self._json_loads_list(mr["notes_json"]),
                    "executed_scripts": self._json_loads_list(mr["executed_scripts_json"]),
                    "file_exports": self._json_loads_list(mr["file_exports_json"]),
                    "status": (mr["status"] if "status" in mr_keys else None) or "completed",
                    "coverage": self._json_loads_dict(mr["coverage_json"]) if "coverage_json" in mr_keys else {},
                    "calculations": self._json_loads_list(mr["calculations_json"]) if "calculations_json" in mr_keys else [],
                    "warnings": self._json_loads_list(mr["warnings_json"]) if "warnings_json" in mr_keys else [],
                    "created_at": mr["created_at"],
                }
            )
        session["messages"] = messages
        session["message_count"] = len(messages)
        return session

    def rename_chat_session(self, session_id: str, title: str) -> Optional[dict[str, Any]]:
        sid = (session_id or "").strip()
        clean_title = " ".join((title or "").strip().split())
        if not clean_title:
            raise ValueError("Sohbet başlığı boş olamaz.")
        clean_title = clean_title[:120]
        now = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            cur = self._conn.execute(
                "UPDATE chat_sessions SET title = ?, updated_at = ? WHERE id = ?",
                (clean_title, now, sid),
            )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_chat_session(sid)

    def delete_chat_session(self, session_id: str) -> bool:
        sid = (session_id or "").strip()
        with self._write_lock:
            cur = self._conn.execute("DELETE FROM chat_sessions WHERE id = ?", (sid,))
            self._conn.commit()
            return cur.rowcount > 0

    def append_chat_message(
        self,
        session_id: str,
        role: str,
        content: str,
        mode: Optional[str] = None,
        meta: Optional[str] = None,
        provider_used: Optional[str] = None,
        thinking: Optional[str] = None,
        citations: Optional[list[dict[str, Any]]] = None,
        notes: Optional[list[str]] = None,
        executed_scripts: Optional[list[dict[str, Any]]] = None,
        file_exports: Optional[list[dict[str, Any]]] = None,
        model_name: Optional[str] = None,
        status: Optional[str] = None,
        coverage: Optional[dict[str, Any]] = None,
        calculations: Optional[list[dict[str, Any]]] = None,
        warnings: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        sid = (session_id or "").strip() or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        clean_role = "user" if role == "user" else "assistant"
        clean_status = str(status or "completed").strip() or "completed"
        with self._write_lock:
            sess = self._conn.execute("SELECT id, title, mode, model_name FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
            if not sess:
                init_title = self._derive_chat_title(content) if clean_role == "user" else "Yeni sohbet"
                self._conn.execute(
                    "INSERT INTO chat_sessions (id, title, mode, model_name, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (sid, init_title, (mode or "assistant"), model_name, now, now),
                )
            else:
                new_title = sess["title"]
                if clean_role == "user" and (not new_title or new_title == "Yeni sohbet"):
                    new_title = self._derive_chat_title(content)
                self._conn.execute(
                    "UPDATE chat_sessions SET title = ?, mode = COALESCE(?, mode), model_name = COALESCE(?, model_name), updated_at = ? WHERE id = ?",
                    (new_title, mode, model_name, now, sid),
                )
            cur = self._conn.execute(
                """
                INSERT INTO chat_messages (
                    session_id, role, content, mode, meta, provider_used, thinking,
                    citations_json, notes_json, executed_scripts_json, file_exports_json,
                    status, coverage_json, calculations_json, warnings_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    clean_role,
                    content or "",
                    mode,
                    meta,
                    provider_used,
                    thinking or "",
                    json.dumps(citations or [], ensure_ascii=False),
                    json.dumps(notes or [], ensure_ascii=False),
                    json.dumps(executed_scripts or [], ensure_ascii=False),
                    json.dumps(file_exports or [], ensure_ascii=False),
                    clean_status,
                    json.dumps(coverage or {}, ensure_ascii=False),
                    json.dumps(calculations or [], ensure_ascii=False),
                    json.dumps(warnings or [], ensure_ascii=False),
                    now,
                ),
            )
            self._conn.commit()
            msg_id = int(cur.lastrowid)
        return {
            "id": msg_id,
            "session_id": sid,
            "role": clean_role,
            "content": content or "",
            "mode": mode,
            "meta": meta,
            "provider_used": provider_used,
            "thinking": thinking or "",
            "citations": citations or [],
            "notes": notes or [],
            "executed_scripts": executed_scripts or [],
            "file_exports": file_exports or [],
            "status": clean_status,
            "coverage": coverage or {},
            "calculations": calculations or [],
            "warnings": warnings or [],
            "created_at": now,
        }

    def get_recent_chat_history(self, session_id: str, limit_messages: int = 8) -> list[dict[str, str]]:
        sid = (session_id or "").strip()
        if not sid:
            return []
        rows = self._conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
            (sid, max(1, int(limit_messages))),
        ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def get_session_context_messages(self, session_id: str, limit_messages: int = 12) -> list[dict[str, Any]]:
        """Yalnızca ilgili oturuma ait yapısal mesaj geçmişini (atıflar + kapsama dahil) kronolojik sırada döner."""
        sid = (session_id or "").strip()
        if not sid:
            return []
        rows = self._conn.execute(
            """
            SELECT id, role, content, citations_json, coverage_json, calculations_json, status, created_at
            FROM chat_messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (sid, max(1, int(limit_messages))),
        ).fetchall()
        items: list[dict[str, Any]] = []
        for r in reversed(rows):
            items.append(
                {
                    "id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "citations": self._json_loads_list(r["citations_json"]),
                    "coverage": self._json_loads_dict(r["coverage_json"]),
                    "calculations": self._json_loads_list(r["calculations_json"]),
                    "status": r["status"] or "completed",
                    "created_at": r["created_at"],
                }
            )
        return items

    def register_close_hook(self, fn: Any) -> None:
        if fn not in self._close_hooks:
            self._close_hooks.append(fn)

    def close(self) -> None:
        for fn in list(self._close_hooks):
            try:
                fn()
            except Exception:
                pass
        self._close_hooks.clear()
        self._conn.close()

