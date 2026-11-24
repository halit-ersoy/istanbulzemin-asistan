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
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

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
        self._is_closed = False
        self._reloaded_catalog: Optional["CatalogModel"] = None
        self._bound_profile_file: Optional[Path] = None
        self._bound_profile_name: Optional[str] = None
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
        for table in ("chunks", "section_profiles", "document_profiles"):
            tcols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if "embedding_model" not in tcols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN embedding_model TEXT")
            if "embedding_dim" not in tcols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN embedding_dim INTEGER")
        idx_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(index_versions)")}
        for col_name, col_def in (
            ("embedding_digest", "TEXT"),
            ("embedding_dim", "INTEGER"),
            ("query_format", "TEXT"),
            ("document_format", "TEXT"),
        ):
            if col_name not in idx_cols:
                self._conn.execute(f"ALTER TABLE index_versions ADD COLUMN {col_name} {col_def}")
        chat_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(chat_messages)")}
        for col_name, col_def in (
            ("status", "TEXT NOT NULL DEFAULT 'completed'"),
            ("coverage_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("calculations_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("warnings_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("interactive_cards_json", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if col_name not in chat_cols:
                self._conn.execute(f"ALTER TABLE chat_messages ADD COLUMN {col_name} {col_def}")
        sess_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(chat_sessions)")}
        for col_name, col_def in (
            ("title_source", "TEXT NOT NULL DEFAULT 'provisional'"),
            ("title_locked", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in sess_cols:
                self._conn.execute(f"ALTER TABLE chat_sessions ADD COLUMN {col_name} {col_def}")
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
            CREATE TABLE IF NOT EXISTS vector_reindex_checkpoints (
                job_key TEXT PRIMARY KEY,
                target_model TEXT NOT NULL,
                model_digest TEXT,
                target_dim INTEGER,
                query_format TEXT,
                document_format TEXT,
                collection_name TEXT,
                current_level INTEGER NOT NULL DEFAULT 1,
                last_record_id INTEGER NOT NULL DEFAULT 0,
                processed_l1 INTEGER NOT NULL DEFAULT 0,
                processed_l2 INTEGER NOT NULL DEFAULT 0,
                processed_l3 INTEGER NOT NULL DEFAULT 0,
                cumulative_duration_sec REAL NOT NULL DEFAULT 0.0,
                run_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'in_progress',
                error_message TEXT,
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            );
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
            CREATE TABLE IF NOT EXISTS organization_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                legal_name TEXT NOT NULL,
                address TEXT NOT NULL DEFAULT '',
                signatory_name TEXT NOT NULL DEFAULT '',
                signatory_title TEXT NOT NULL DEFAULT '',
                require_tc_kimlik INTEGER NOT NULL DEFAULT 0,
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_org_profiles_default ON organization_profiles(is_default DESC, id ASC);
            CREATE TABLE IF NOT EXISTS official_document_drafts (
                document_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                session_id TEXT,
                document_type TEXT NOT NULL DEFAULT 'official_letter',
                user_request TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'collecting',
                fields_json TEXT NOT NULL DEFAULT '{}',
                provenance_json TEXT NOT NULL DEFAULT '{}',
                options_context_json TEXT NOT NULL DEFAULT '{}',
                citations_json TEXT NOT NULL DEFAULT '[]',
                pdf_export_json TEXT,
                save_to_desktop INTEGER NOT NULL DEFAULT 0,
                require_tc_kimlik INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_official_drafts_session ON official_document_drafts(session_id, updated_at);
            CREATE TABLE IF NOT EXISTS official_document_questions (
                question_id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL REFERENCES official_document_drafts(document_id) ON DELETE CASCADE,
                task_id TEXT NOT NULL,
                session_id TEXT,
                field_id TEXT NOT NULL,
                prompt_text TEXT NOT NULL,
                field_label TEXT NOT NULL,
                options_json TEXT NOT NULL DEFAULT '[]',
                allow_free_text INTEGER NOT NULL DEFAULT 1,
                free_text_placeholder TEXT NOT NULL DEFAULT '',
                is_sensitive INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                display_answer TEXT,
                answered_source TEXT,
                idempotency_key TEXT,
                response_payload_json TEXT,
                message_id INTEGER,
                created_at TEXT NOT NULL,
                answered_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_official_questions_doc ON official_document_questions(document_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_official_questions_session ON official_document_questions(session_id, status);

            -- Kanıtlı Toplu Araştırma ve Geçici Bilgi Deposu (Göreve Özel & Yeniden Açılabilir)
            CREATE TABLE IF NOT EXISTS bulk_research_plans (
                task_id TEXT PRIMARY KEY,
                session_id TEXT,
                user_request TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                inclusion_criterion TEXT NOT NULL,
                criterion_label TEXT NOT NULL,
                filters_json TEXT NOT NULL DEFAULT '{}',
                requested_columns_json TEXT NOT NULL DEFAULT '[]',
                output_type TEXT NOT NULL DEFAULT 'xlsx',
                status TEXT NOT NULL DEFAULT 'planning',
                phase TEXT NOT NULL DEFAULT 'plan',
                data_snapshot_at TEXT NOT NULL,
                total_accessible_docs INTEGER NOT NULL DEFAULT 0,
                candidate_docs_total INTEGER NOT NULL DEFAULT 0,
                scanned_docs_count INTEGER NOT NULL DEFAULT 0,
                unreadable_docs_count INTEGER NOT NULL DEFAULT 0,
                re_search_count INTEGER NOT NULL DEFAULT 0,
                inspected_records_count INTEGER NOT NULL DEFAULT 0,
                dataset_version INTEGER NOT NULL DEFAULT 0,
                dataset_json TEXT,
                output_file_json TEXT,
                clarification_question_id TEXT,
                clarification_document_id TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_bulk_plans_session ON bulk_research_plans(session_id, updated_at);
            CREATE INDEX IF NOT EXISTS idx_bulk_plans_status ON bulk_research_plans(status, updated_at);

            CREATE TABLE IF NOT EXISTS bulk_document_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES bulk_research_plans(task_id) ON DELETE CASCADE,
                doc_id INTEGER NOT NULL,
                version_id INTEGER,
                sha256 TEXT,
                file_name TEXT NOT NULL,
                health_status TEXT NOT NULL,
                discovery_source TEXT NOT NULL DEFAULT 'scan',
                priority_score REAL NOT NULL DEFAULT 0.0,
                scan_status TEXT NOT NULL DEFAULT 'pending',
                last_offset INTEGER NOT NULL DEFAULT 0,
                total_units INTEGER NOT NULL DEFAULT 0,
                extracted_count INTEGER NOT NULL DEFAULT 0,
                locations_summary TEXT NOT NULL DEFAULT '',
                error_reason TEXT,
                updated_at TEXT NOT NULL,
                UNIQUE(task_id, doc_id)
            );
            CREATE INDEX IF NOT EXISTS idx_bulk_queue_task_status ON bulk_document_queue(task_id, scan_status, doc_id);

            CREATE TABLE IF NOT EXISTS bulk_entity_candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES bulk_research_plans(task_id) ON DELETE CASCADE,
                candidate_key TEXT NOT NULL,
                display_name TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                distinguishing_context TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'candidate',
                status_label TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                fields_json TEXT NOT NULL DEFAULT '{}',
                pass2_checked INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE(task_id, candidate_key)
            );
            CREATE INDEX IF NOT EXISTS idx_bulk_cand_task ON bulk_entity_candidates(task_id, status);

            CREATE TABLE IF NOT EXISTS bulk_evidence_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES bulk_research_plans(task_id) ON DELETE CASCADE,
                evidence_fingerprint TEXT NOT NULL,
                candidate_key TEXT NOT NULL,
                doc_id INTEGER NOT NULL,
                version_id INTEGER,
                file_name TEXT NOT NULL,
                location_label TEXT NOT NULL,
                page_number INTEGER,
                sheet_name TEXT,
                row_index INTEGER,
                section_title TEXT,
                role_in_doc TEXT NOT NULL DEFAULT 'participant',
                fact_type TEXT NOT NULL,
                fact_value TEXT NOT NULL,
                event_date TEXT NOT NULL DEFAULT '',
                expiry_date TEXT NOT NULL DEFAULT '',
                project_or_site TEXT NOT NULL DEFAULT '',
                company_name TEXT NOT NULL DEFAULT '',
                is_signed INTEGER,
                is_template_or_blank INTEGER NOT NULL DEFAULT 0,
                excerpt TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(task_id, evidence_fingerprint)
            );
            CREATE INDEX IF NOT EXISTS idx_bulk_ev_task_cand ON bulk_evidence_records(task_id, candidate_key);
        """)
        cp_cols = {
            r[1]
            for r in self._conn.execute("PRAGMA table_info(vector_reindex_checkpoints)").fetchall()
        }
        for col_name, col_def in (
            ("cumulative_duration_sec", "REAL NOT NULL DEFAULT 0.0"),
            ("run_count", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in cp_cols:
                self._conn.execute(f"ALTER TABLE vector_reindex_checkpoints ADD COLUMN {col_name} {col_def}")
        self._conn.commit()

    def _resolve_active_catalog(self) -> "CatalogModel":
        cur = self
        seen: set[int] = set()
        while getattr(cur, "_reloaded_catalog", None) is not None and id(cur) not in seen:
            seen.add(id(cur))
            cur = cur._reloaded_catalog
        return cur

    def bind_active_profile(self, profile_file: Optional[Path | str], profile_name: Optional[str]) -> None:
        if profile_file and profile_name and str(profile_name).strip() not in {"custom", "default", "memory"}:
            self._bound_profile_file = Path(profile_file).resolve()
            self._bound_profile_name = str(profile_name).strip()
        else:
            self._bound_profile_file = None
            self._bound_profile_name = None

    def _verify_bound_profile_still_active(self) -> None:
        target = self._resolve_active_catalog()
        pfile = getattr(target, "_bound_profile_file", None)
        pname = getattr(target, "_bound_profile_name", None)
        if not pfile or not pname:
            return
        try:
            from services.profile_switch_service import ProfileSwitchInProgressError, is_write_gate_bypassed
            if is_write_gate_bypassed():
                return
            if Path(pfile).is_file():
                cfg = None
                for _attempt in range(3):
                    try:
                        cfg = json.loads(Path(pfile).read_text(encoding="utf-8"))
                        break
                    except Exception:
                        import time as _t
                        _t.sleep(0.01)
                if isinstance(cfg, dict):
                    cur_active = str(cfg.get("active_profile") or "").strip()
                    if cur_active and cur_active != pname:
                        raise ProfileSwitchInProgressError(
                            f"Aktif embedding profili değişti ('{pname}' -> '{cur_active}'); "
                            f"eski süreç yeni hedefe yeniden bağlanmadan yazamaz ({target.db_path})."
                        )
        except ImportError:
            pass

    def _prepare_write_target(self) -> "CatalogModel":
        """Yazma kapısı varsa bekler ve süreç yeniden yüklendiyse aktif kataloğa yönlendirir."""
        self._check_profile_switch_write_gate()
        self._verify_bound_profile_still_active()
        return self._resolve_active_catalog()

    def _check_profile_switch_write_gate(self) -> None:
        if not self.db_path or str(self.db_path) == ":memory:":
            return
        try:
            from services.profile_switch_service import wait_or_reject_if_write_gated
            wait_or_reject_if_write_gated(self.db_path)
        except ImportError:
            pass

    @contextmanager
    def atomic(self):
        """One file's metadata/content/profiles/jobs commit together or not at all."""
        self._check_profile_switch_write_gate()
        self._verify_bound_profile_still_active()
        with self._write_lock:
            if getattr(self, "_is_closed", False):
                from services.profile_switch_service import ProfileSwitchInProgressError
                raise ProfileSwitchInProgressError(
                    f"Katalog bağlantısı profil değişimi nedeniyle kapatıldı ({self.db_path}); lütfen aktif profil üzerinden yeniden deneyin."
                )
            outer = self._conn.atomic_depth == 0
            if outer:
                self._check_profile_switch_write_gate()
                self._verify_bound_profile_still_active()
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
        target = self._prepare_write_target()
        if target is not self:
            return target.upsert_document(*args, **kwargs)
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
        embedding_model: Optional[str] = None,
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
                emb_vec = embeddings[idx] if embeddings and idx < len(embeddings) else None
                emb_json = json.dumps(emb_vec) if emb_vec is not None else None
                emb_dim = len(emb_vec) if isinstance(emb_vec, list) and emb_vec else None
                emb_mdl = str(embedding_model) if (emb_vec is not None and embedding_model) else None
                cur.execute(
                    """
                    INSERT INTO chunks (
                        doc_id, version_id, chunk_index, text, normalized_text,
                        char_start, char_end, page_number, section_title,
                        section_id, section_path, element_type, is_table,
                        embedding_json, embedding_model, embedding_dim
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        emb_mdl,
                        emb_dim,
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
                c.embedding_model,
                c.embedding_dim,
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
        embedding_model: Optional[str] = None,
    ) -> int:
        """Seviye 2 Bölüm Anlam Kartını (`section_profiles`) kaydeder."""
        target = self._prepare_write_target()
        if target is not self:
            return target.save_section_profile(card, embedding=embedding, embedding_model=embedding_model)
        with self.atomic():
            cur = self._conn.cursor()
            norm_sum = normalize_turkish(f"{card.section_path} {card.summary} {' '.join(card.key_concepts)}")
            emb_json = json.dumps(embedding) if embedding else None
            emb_dim = len(embedding) if isinstance(embedding, list) and embedding else None
            emb_mdl = str(embedding_model) if (embedding and embedding_model) else None
            cur.execute(
                """
                INSERT INTO section_profiles (
                    doc_id, version_id, index_version_id, section_db_id,
                    section_id, section_title, section_path,
                    page_start, page_end, char_start, char_end,
                    summary, normalized_summary,
                    key_concepts_json, key_amounts_json, key_dates_json,
                    exceptions_notes_json, source_chunk_ids_json,
                    embedding_json, embedding_model, embedding_dim, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    emb_mdl,
                    emb_dim,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            return int(cur.lastrowid)

    def save_document_profile(
        self,
        card: DocumentProfileCard,
        embedding: Optional[list[float]] = None,
        embedding_model: Optional[str] = None,
    ) -> int:
        """Seviye 1 Belge Anlam Kartını (`document_profiles`) kaydeder."""
        target = self._prepare_write_target()
        if target is not self:
            return target.save_document_profile(card, embedding=embedding, embedding_model=embedding_model)
        with self.atomic():
            cur = self._conn.cursor()
            norm_sum = normalize_turkish(
                f"{card.subject} {card.purpose} {card.scope} {card.overall_summary} "
                f"{' '.join(card.key_entities)} {' '.join(card.related_project_codes)}"
            )
            emb_json = json.dumps(embedding) if embedding else None
            emb_dim = len(embedding) if isinstance(embedding, list) and embedding else None
            emb_mdl = str(embedding_model) if (embedding and embedding_model) else None
            cur.execute(
                """
                INSERT INTO document_profiles (
                    doc_id, version_id, index_version_id,
                    document_type, subject, purpose, scope,
                    overall_summary, normalized_summary,
                    key_entities_json, related_project_codes_json,
                    section_map_json, section_profile_ids_json,
                    embedding_json, embedding_model, embedding_dim, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    emb_mdl,
                    emb_dim,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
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

    def update_embeddings_batch(
        self,
        table: str,
        pairs: list[tuple[int, list[float]]],
        embedding_model: Optional[str] = None,
    ) -> int:
        """Seçilen tabloda (chunks / section_profiles / document_profiles) embedding_json, embedding_model ve embedding_dim alanlarını toplu günceller."""
        if table not in {"chunks", "section_profiles", "document_profiles"}:
            raise ValueError(f"Geçersiz vektör tablosu: {table}")
        if not pairs:
            return 0
        with self.atomic():
            if embedding_model is not None:
                mdl = str(embedding_model)
                payload = [(json.dumps(vec), mdl, len(vec), int(row_id)) for row_id, vec in pairs]
                self._conn.executemany(
                    f"UPDATE {table} SET embedding_json = ?, embedding_model = ?, embedding_dim = ? WHERE id = ?",
                    payload,
                )
            else:
                payload = [(json.dumps(vec), len(vec), int(row_id)) for row_id, vec in pairs]
                self._conn.executemany(
                    f"UPDATE {table} SET embedding_json = ?, embedding_dim = ? WHERE id = ?",
                    payload,
                )
        return len(payload)

    def record_embedding_profile_version(
        self,
        embedding_model: str,
        embedding_digest: Optional[str] = None,
        embedding_dim: Optional[int] = None,
        query_format: Optional[str] = None,
        document_format: Optional[str] = None,
    ) -> int:
        """Aktif `index_versions` kaydında embedding model kimliği, digest, gerçek boyut ve girdi biçimlerini saklar."""
        idx_id = self.ensure_default_index_version()
        with self.atomic():
            cur_row = self._conn.execute(
                "SELECT id FROM index_versions WHERE is_current = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            target_id = int(cur_row["id"]) if cur_row else idx_id
            self._conn.execute(
                """
                UPDATE index_versions
                SET embedding_model = ?,
                    embedding_digest = COALESCE(?, embedding_digest),
                    embedding_dim = COALESCE(?, embedding_dim),
                    query_format = COALESCE(?, query_format),
                    document_format = COALESCE(?, document_format)
                WHERE id = ?
                """,
                (
                    str(embedding_model),
                    embedding_digest,
                    int(embedding_dim) if embedding_dim is not None else None,
                    query_format,
                    document_format,
                    target_id,
                ),
            )
        return target_id

    def get_active_embedding_metadata(self) -> dict[str, Any]:
        """Katalogdaki aktif L1/L2/L3 kayıtlarının ve `index_versions` satırının embedding kimlik özetini döner."""
        cur = self._conn.cursor()
        idx_row = cur.execute(
            """
            SELECT id, version_tag, embedding_model, embedding_digest, embedding_dim, query_format, document_format
            FROM index_versions
            WHERE is_current = 1
            ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
        idx_info = dict(idx_row) if idx_row else {}

        observed_models: set[str] = set()
        observed_dims: set[int] = set()
        has_untagged_vectors = False

        for query_sql in (
            """
            SELECT DISTINCT c.embedding_model, c.embedding_dim
            FROM chunks c
            JOIN document_versions v ON v.id = c.version_id
            JOIN documents d ON d.id = c.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0 AND d.is_indexed = 1 AND c.embedding_json IS NOT NULL
            LIMIT 10
            """,
            """
            SELECT DISTINCT p.embedding_model, p.embedding_dim
            FROM document_profiles p
            JOIN document_versions v ON v.id = p.version_id
            JOIN documents d ON d.id = p.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0 AND p.embedding_json IS NOT NULL
            LIMIT 10
            """,
        ):
            for r in cur.execute(query_sql).fetchall():
                mdl = r["embedding_model"]
                dim = r["embedding_dim"]
                if mdl:
                    observed_models.add(str(mdl))
                else:
                    has_untagged_vectors = True
                if dim is not None:
                    observed_dims.add(int(dim))

        if not observed_dims:
            sample = cur.execute(
                """
                SELECT c.embedding_json FROM chunks c
                JOIN document_versions v ON v.id = c.version_id
                JOIN documents d ON d.id = c.doc_id
                WHERE v.is_active = 1 AND d.is_deleted = 0 AND d.is_indexed = 1 AND c.embedding_json IS NOT NULL
                LIMIT 1
                """
            ).fetchone()
            if sample and sample["embedding_json"]:
                try:
                    vec = json.loads(sample["embedding_json"])
                    if isinstance(vec, list) and vec:
                        observed_dims.add(len(vec))
                except Exception:
                    pass

        effective_model: Optional[str] = None
        if len(observed_models) == 1 and not has_untagged_vectors:
            effective_model = next(iter(observed_models))
        elif len(observed_models) == 1 and has_untagged_vectors:
            effective_model = next(iter(observed_models))
        elif not observed_models and has_untagged_vectors:
            idx_m = str(idx_info.get("embedding_model") or "").strip()
            # Guard against legacy pilot bug where index_versions said deterministic-hash-512 while vectors are 768d.
            if idx_m and not (idx_m.startswith("deterministic-hash-") and observed_dims and 512 not in observed_dims):
                effective_model = idx_m
            elif observed_dims and 512 not in observed_dims:
                effective_model = "legacy-untagged-dense"

        return {
            "effective_model": effective_model,
            "observed_models": sorted(observed_models),
            "observed_dims": sorted(observed_dims),
            "mixed_models": len(observed_models) > 1 or (bool(observed_models) and has_untagged_vectors),
            "has_untagged_vectors": has_untagged_vectors,
            "index_version": idx_info,
        }

    def get_recorded_embedding_digest(self) -> Optional[str]:
        """Katalogda `index_versions` veya tamamlanmış `vector_reindex_checkpoints` içinde kayıtlı digest değerini döner.

        Eski kataloglarda kayıtlı digest yoksa otomatik doldurma YAPMAZ (`None` döner).
        """
        cur = self._conn.cursor()
        row = cur.execute(
            """
            SELECT embedding_digest
            FROM index_versions
            WHERE is_current = 1 AND embedding_digest IS NOT NULL AND trim(embedding_digest) != ''
            ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
        if row and row["embedding_digest"]:
            return str(row["embedding_digest"]).strip()
        try:
            cp_row = cur.execute(
                """
                SELECT model_digest
                FROM vector_reindex_checkpoints
                WHERE status = 'completed' AND model_digest IS NOT NULL AND trim(model_digest) != ''
                ORDER BY updated_at DESC LIMIT 1
                """
            ).fetchone()
            if cp_row and cp_row["model_digest"]:
                return str(cp_row["model_digest"]).strip()
        except sqlite3.OperationalError:
            pass
        return None

    def get_embedding_level_stats(
        self,
        level: int,
        target_model: Optional[str] = None,
        target_dim: Optional[int] = None,
    ) -> dict[str, Any]:
        """Seviye 1/2/3 için toplam, aktif, pasif, boş metin ve hedef modelle eşleşen kayıt sayılarını hesaplar."""
        cur = self._conn.cursor()
        if level == 1:
            total = int(cur.execute("SELECT COUNT(*) FROM document_profiles").fetchone()[0])
            active = int(
                cur.execute(
                    """
                    SELECT COUNT(*) FROM document_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0
                    """
                ).fetchone()[0]
            )
            empty_cnt = int(
                cur.execute(
                    """
                    SELECT COUNT(*) FROM document_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0
                      AND trim(coalesce(p.subject,'') || coalesce(p.purpose,'') || coalesce(p.scope,'') || coalesce(p.overall_summary,'')) = ''
                    """
                ).fetchone()[0]
            )
            matched_rows = (
                cur.execute(
                    """
                    SELECT p.embedding_model, p.embedding_dim, COUNT(*) AS cnt
                    FROM document_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0 AND p.embedding_json IS NOT NULL
                    GROUP BY p.embedding_model, p.embedding_dim
                    """
                ).fetchall()
            )
        elif level == 2:
            total = int(cur.execute("SELECT COUNT(*) FROM section_profiles").fetchone()[0])
            active = int(
                cur.execute(
                    """
                    SELECT COUNT(*) FROM section_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0
                    """
                ).fetchone()[0]
            )
            empty_cnt = int(
                cur.execute(
                    """
                    SELECT COUNT(*) FROM section_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0
                      AND trim(coalesce(p.section_title,'') || coalesce(p.section_path,'') || coalesce(p.summary,'')) = ''
                    """
                ).fetchone()[0]
            )
            matched_rows = (
                cur.execute(
                    """
                    SELECT p.embedding_model, p.embedding_dim, COUNT(*) AS cnt
                    FROM section_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0 AND p.embedding_json IS NOT NULL
                    GROUP BY p.embedding_model, p.embedding_dim
                    """
                ).fetchall()
            )
        elif level == 3:
            total = int(cur.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            active = int(
                cur.execute(
                    """
                    SELECT COUNT(*) FROM chunks c
                    JOIN document_versions v ON v.id = c.version_id
                    JOIN documents d ON d.id = c.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0 AND d.is_indexed = 1
                    """
                ).fetchone()[0]
            )
            empty_cnt = int(
                cur.execute(
                    """
                    SELECT COUNT(*) FROM chunks c
                    JOIN document_versions v ON v.id = c.version_id
                    JOIN documents d ON d.id = c.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0 AND d.is_indexed = 1
                      AND trim(coalesce(c.text,'')) = ''
                    """
                ).fetchone()[0]
            )
            matched_rows = (
                cur.execute(
                    """
                    SELECT c.embedding_model, c.embedding_dim, COUNT(*) AS cnt
                    FROM chunks c
                    JOIN document_versions v ON v.id = c.version_id
                    JOIN documents d ON d.id = c.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0 AND d.is_indexed = 1 AND c.embedding_json IS NOT NULL
                    GROUP BY c.embedding_model, c.embedding_dim
                    """
                ).fetchall()
            )
        else:
            raise ValueError(f"Geçersiz seviye: {level}")

        already_matched = 0
        if target_model and target_dim:
            norm_target = str(target_model).strip().lower()
            if ":" not in norm_target and not norm_target.startswith("deterministic-hash-"):
                norm_target = f"{norm_target}:latest"
            for r in matched_rows:
                rm = str(r["embedding_model"] or "").strip().lower()
                if rm and ":" not in rm and not rm.startswith("deterministic-hash-"):
                    rm = f"{rm}:latest"
                if rm == norm_target and r["embedding_dim"] == int(target_dim):
                    already_matched += int(r["cnt"])

        return {
            "level": level,
            "total_rows": total,
            "active_rows": active,
            "inactive_rows": max(0, total - active),
            "empty_text_rows": empty_cnt,
            "already_matched": already_matched,
        }

    def iter_active_embedding_pages(
        self,
        level: int,
        page_size: int = 256,
        after_id: int = 0,
    ):
        """Anahtar tabanlı (keyset) sayfalama ile L1/L2/L3 aktif kayıtlarını bellek dostu şekilde üretir."""
        last_id = max(0, int(after_id))
        safe_page = max(1, int(page_size))
        while True:
            if level == 1:
                rows = self._conn.execute(
                    """
                    SELECT p.*, p.id AS record_id, d.file_path, d.file_name, d.confidentiality
                    FROM document_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0 AND p.id > ?
                    ORDER BY p.id ASC
                    LIMIT ?
                    """,
                    (last_id, safe_page),
                ).fetchall()
            elif level == 2:
                rows = self._conn.execute(
                    """
                    SELECT p.*, p.id AS record_id, d.file_path, d.file_name, d.confidentiality
                    FROM section_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0 AND p.id > ?
                    ORDER BY p.id ASC
                    LIMIT ?
                    """,
                    (last_id, safe_page),
                ).fetchall()
            elif level == 3:
                rows = self._conn.execute(
                    """
                    SELECT c.id AS chunk_id, c.id AS record_id, c.doc_id, c.version_id, c.chunk_index,
                           c.text, c.page_number, c.section_id, c.section_title,
                           c.embedding_json, c.embedding_model, c.embedding_dim,
                           d.file_path, d.file_name, d.confidentiality
                    FROM chunks c
                    JOIN document_versions v ON v.id = c.version_id
                    JOIN documents d ON d.id = c.doc_id
                    WHERE v.is_active = 1 AND d.is_deleted = 0 AND d.is_indexed = 1 AND c.id > ?
                    ORDER BY c.id ASC
                    LIMIT ?
                    """,
                    (last_id, safe_page),
                ).fetchall()
            else:
                raise ValueError(f"Geçersiz seviye: {level}")

            if not rows:
                break
            page = [dict(r) for r in rows]
            last_id = int(page[-1]["record_id"])
            yield page

    def get_vector_reindex_checkpoint(self, job_key: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM vector_reindex_checkpoints WHERE job_key = ?",
            (str(job_key),),
        ).fetchone()
        return dict(row) if row else None

    def upsert_vector_reindex_checkpoint(
        self,
        job_key: str,
        target_model: str,
        model_digest: Optional[str],
        target_dim: Optional[int],
        query_format: Optional[str],
        document_format: Optional[str],
        collection_name: Optional[str],
        current_level: int,
        last_record_id: int,
        processed_l1: int,
        processed_l2: int,
        processed_l3: int,
        status: str = "in_progress",
        error_message: Optional[str] = None,
        cumulative_duration_sec: Optional[float] = None,
        run_count: Optional[int] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        completed_at = now if status == "completed" else None
        with self.atomic():
            self._conn.execute(
                """
                INSERT INTO vector_reindex_checkpoints (
                    job_key, target_model, model_digest, target_dim,
                    query_format, document_format, collection_name,
                    current_level, last_record_id,
                    processed_l1, processed_l2, processed_l3,
                    cumulative_duration_sec, run_count,
                    status, error_message, started_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_key) DO UPDATE SET
                    target_model=excluded.target_model,
                    model_digest=COALESCE(excluded.model_digest, vector_reindex_checkpoints.model_digest),
                    target_dim=COALESCE(excluded.target_dim, vector_reindex_checkpoints.target_dim),
                    query_format=COALESCE(excluded.query_format, vector_reindex_checkpoints.query_format),
                    document_format=COALESCE(excluded.document_format, vector_reindex_checkpoints.document_format),
                    collection_name=COALESCE(excluded.collection_name, vector_reindex_checkpoints.collection_name),
                    current_level=excluded.current_level,
                    last_record_id=excluded.last_record_id,
                    processed_l1=excluded.processed_l1,
                    processed_l2=excluded.processed_l2,
                    processed_l3=excluded.processed_l3,
                    cumulative_duration_sec=COALESCE(excluded.cumulative_duration_sec, vector_reindex_checkpoints.cumulative_duration_sec),
                    run_count=COALESCE(excluded.run_count, vector_reindex_checkpoints.run_count),
                    status=excluded.status,
                    error_message=excluded.error_message,
                    updated_at=excluded.updated_at,
                    completed_at=COALESCE(excluded.completed_at, vector_reindex_checkpoints.completed_at)
                """,
                (
                    str(job_key),
                    str(target_model),
                    model_digest,
                    target_dim,
                    query_format,
                    document_format,
                    collection_name,
                    int(current_level),
                    int(last_record_id),
                    int(processed_l1),
                    int(processed_l2),
                    int(processed_l3),
                    float(cumulative_duration_sec) if cumulative_duration_sec is not None else 0.0,
                    int(run_count) if run_count is not None else 1,
                    str(status),
                    error_message,
                    now,
                    now,
                    completed_at,
                ),
            )

    @staticmethod
    def clone_sqlite_candidate(source_path: Path | str, target_path: Path | str, overwrite: bool = False) -> dict[str, Any]:
        """WAL modundaki canlı SQLite kataloğunu Online Backup API ile güvenli bir aday kopyaya çoğaltır.

        Kaynak ve hedef yolun aynı olmasını kesinlikle reddeder.
        """
        src = Path(source_path).resolve()
        dst = Path(target_path).resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Kaynak katalog bulunamadı: {src}")
        if src == dst or (dst.exists() and os.path.samefile(src, dst)):
            raise ValueError(f"Kaynak ve hedef katalog yolu aynı olamaz: {src}")
        if dst.exists() and not overwrite:
            raise FileExistsError(f"Hedef aday katalog zaten var (--overwrite veya --resume kullanın): {dst}")

        dst.parent.mkdir(parents=True, exist_ok=True)
        for sidecar in (Path(str(dst) + "-wal"), Path(str(dst) + "-shm")):
            if sidecar.exists() and overwrite:
                sidecar.unlink()

        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
        dst_conn = sqlite3.connect(str(dst), timeout=30)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
            check = dst_conn.execute("PRAGMA quick_check;").fetchone()
            if not check or check[0] != "ok":
                raise RuntimeError(f"Aday SQLite bütünlük denetimi başarısız: {check}")
        finally:
            dst_conn.close()
            src_conn.close()

        cat = CatalogModel(dst)
        try:
            l1 = cat.get_embedding_level_stats(1)
            l2 = cat.get_embedding_level_stats(2)
            l3 = cat.get_embedding_level_stats(3)
            meta = cat.get_active_embedding_metadata()
        finally:
            cat.close()

        return {
            "source_db": str(src),
            "target_db": str(dst),
            "size_bytes": dst.stat().st_size,
            "levels": {"level1": l1, "level2": l2, "level3": l3},
            "source_embedding_metadata": meta,
        }

    def save_extracted_fact(self, fact: ExtractedFactRecord) -> int:
        """Kaynaklı bilgi ve varlık adayını (`extracted_facts`) kaydeder."""
        target = self._prepare_write_target()
        if target is not self:
            return target.save_extracted_fact(fact)
        with self.atomic():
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
            return int(cur.lastrowid)

    def enqueue_processing_job(self, job: ProcessingJobRecord) -> int:
        """Kalıcı iş kuyruğuna (`processing_jobs`) yeni görev ekler veya mevcut görevi döner."""
        target = self._prepare_write_target()
        if target is not self:
            return target.enqueue_processing_job(job)
        with self.atomic():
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
            return int(cur.lastrowid)

    def update_job_status(
        self,
        job_id: int,
        status: JobStatus,
        error_message: Optional[str] = None,
        increment_attempt: bool = False,
    ) -> None:
        target = self._prepare_write_target()
        if target is not self:
            return target.update_job_status(
                job_id=job_id,
                status=status,
                error_message=error_message,
                increment_attempt=increment_attempt,
            )
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.atomic():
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
        target = self._prepare_write_target()
        if target is not self:
            return target.record_migration_ledger(
                migration_id=migration_id,
                stage_name=stage_name,
                status=status,
                index_version_tag=index_version_tag,
                llm_model=llm_model,
                embedding_model=embedding_model,
                chunking_strategy=chunking_strategy,
                prompt_template_version=prompt_template_version,
                pipeline_version=pipeline_version,
                data_snapshot_id=data_snapshot_id,
                data_snapshot_sha256=data_snapshot_sha256,
                manifest_path=manifest_path,
                llm_digest=llm_digest,
                embedding_dim=embedding_dim,
                scope_summary=scope_summary,
                rollback_plan=rollback_plan,
                notes=notes,
            )
        now = datetime.now(timezone.utc).isoformat()
        scope_json = json.dumps(scope_summary or {}, ensure_ascii=False)
        rollback_json = json.dumps(rollback_plan or [], ensure_ascii=False)
        with self._write_lock:
            self._check_profile_switch_write_gate()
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

    def trace_from_chunk(self, chunk_id: int) -> Optional[SourceTraceabilityChain]:
        """L3 metin parçasından (`chunks`) doğrudan orijinal belgeye, sürüme ve sayfaya geri döner."""
        cur = self._conn.cursor()
        c_row = cur.execute(
            """
            SELECT c.*, d.file_path, d.file_name, dv.sha256, dv.version_number
            FROM chunks c
            JOIN documents d ON c.doc_id = d.id
            JOIN document_versions dv ON c.version_id = dv.id
            WHERE c.id = ?
            """,
            (chunk_id,),
        ).fetchone()
        if not c_row:
            return None
        page_num = int(c_row["page_number"]) if c_row["page_number"] is not None else 0
        chunk_dict = {
            "id": int(c_row["id"]),
            "chunk_index": int(c_row["chunk_index"] or 0),
            "page_number": c_row["page_number"],
            "char_start": int(c_row["char_start"] or 0),
            "char_end": int(c_row["char_end"] or 0),
            "section_id": c_row["section_id"],
            "section_path": c_row["section_path"] or c_row["section_title"],
            "text": c_row["text"],
        }
        return SourceTraceabilityChain(
            level=3,
            card_or_fact_id=int(c_row["id"]),
            doc_id=int(c_row["doc_id"]),
            file_path=str(c_row["file_path"]),
            file_name=str(c_row["file_name"]),
            sha256=c_row["sha256"],
            version_number=int(c_row["version_number"]),
            page_start=page_num,
            page_end=page_num,
            char_start=int(c_row["char_start"] or 0),
            char_end=int(c_row["char_end"] or 0),
            section_id=c_row["section_id"],
            section_path=c_row["section_path"] or c_row["section_title"],
            source_chunks=[chunk_dict],
        )

    def trace_from_extracted_fact(self, fact_id: int) -> Optional[SourceTraceabilityChain]:
        """Faz 2 Tamamlanma Kriteri: Çıkarılan kaynaklı bilgiden (`extracted_facts`) veya doğrudan L3 parçasından (`chunks`) orijinal dosyaya, bölüme ve parçaya geri döner."""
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
            return self.trace_from_chunk(fact_id)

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
        try:
            from services.chat_title_service import build_provisional_title
            return build_provisional_title(clean)
        except Exception:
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
        target = self._prepare_write_target()
        if target is not self:
            return target.create_chat_session(
                session_id=session_id,
                title=title,
                mode=mode,
                model_name=model_name,
            )
        sid = (session_id or "").strip() or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        raw_explicit = " ".join((title or "").strip().split())
        is_explicit_user_title = bool(raw_explicit and raw_explicit.lower() != "yeni sohbet")
        if is_explicit_user_title:
            clean_title = raw_explicit[:120]
            title_source = "user"
            title_locked = 1
        else:
            clean_title = "Yeni sohbet"
            title_source = "provisional"
            title_locked = 0
        clean_mode = (mode or "assistant").strip() or "assistant"
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.create_chat_session(
                    session_id=session_id,
                    title=title,
                    mode=mode,
                    model_name=model_name,
                )
            existing = self._conn.execute("SELECT * FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
            if existing:
                row_dict = dict(existing)
                row_dict.setdefault("message_count", 0)
                row_dict.setdefault("preview", "")
                return row_dict
            self._conn.execute(
                """
                INSERT INTO chat_sessions (id, title, title_source, title_locked, mode, model_name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, clean_title, title_source, title_locked, clean_mode, model_name, now, now),
            )
            self._conn.commit()
        return {
            "id": sid,
            "title": clean_title,
            "title_source": title_source,
            "title_locked": bool(title_locked),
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
            SELECT s.id, s.title, s.title_source, s.title_locked, s.mode, s.model_name, s.created_at, s.updated_at,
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
            d["title_locked"] = bool(d.get("title_locked"))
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
        session["title_locked"] = bool(session.get("title_locked"))
        session.setdefault("title_source", "provisional")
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
                    "interactive_cards": self._json_loads_list(mr["interactive_cards_json"]) if "interactive_cards_json" in mr_keys else [],
                    "created_at": mr["created_at"],
                }
            )
        session["messages"] = messages
        session["message_count"] = len(messages)
        return session

    def rename_chat_session(self, session_id: str, title: str) -> Optional[dict[str, Any]]:
        target = self._prepare_write_target()
        if target is not self:
            return target.rename_chat_session(session_id=session_id, title=title)
        sid = (session_id or "").strip()
        clean_title = " ".join((title or "").strip().split())
        if not clean_title:
            raise ValueError("Sohbet başlığı boş olamaz.")
        clean_title = clean_title[:120]
        now = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.rename_chat_session(session_id=session_id, title=title)
            cur = self._conn.execute(
                "UPDATE chat_sessions SET title = ?, title_source = 'user', title_locked = 1, updated_at = ? WHERE id = ?",
                (clean_title, now, sid),
            )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_chat_session(sid)

    def update_auto_chat_title(
        self,
        session_id: str,
        title: str,
        *,
        title_source: str = "auto_fallback",
    ) -> Optional[dict[str, Any]]:
        """Otomatik (yerel model veya yedek) sohbet başlığını günceller; kullanıcının elle verdiği başlığı ASLA ezmez."""
        target = self._prepare_write_target()
        if target is not self:
            return target.update_auto_chat_title(
                session_id=session_id,
                title=title,
                title_source=title_source,
            )
        sid = (session_id or "").strip()
        if not sid:
            return None
        try:
            from services.chat_title_service import scrub_sensitive_title_text
            clean_title = scrub_sensitive_title_text(title)
        except Exception:
            clean_title = " ".join((title or "").strip().split())
        if not clean_title:
            return self.get_chat_session(sid)
        clean_title = clean_title[:120]
        clean_src = str(title_source or "auto_fallback").strip() or "auto_fallback"
        now = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.update_auto_chat_title(
                    session_id=session_id,
                    title=title,
                    title_source=title_source,
                )
            row = self._conn.execute(
                "SELECT id, title, title_source, title_locked FROM chat_sessions WHERE id = ?",
                (sid,),
            ).fetchone()
            if not row:
                return None
            if bool(row["title_locked"]) or str(row["title_source"] or "") == "user":
                return self.get_chat_session(sid)
            self._conn.execute(
                "UPDATE chat_sessions SET title = ?, title_source = ?, updated_at = ? WHERE id = ?",
                (clean_title, clean_src, now, sid),
            )
            self._conn.commit()
        return self.get_chat_session(sid)

    def delete_chat_session(self, session_id: str) -> bool:
        target = self._prepare_write_target()
        if target is not self:
            return target.delete_chat_session(session_id=session_id)
        sid = (session_id or "").strip()
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.delete_chat_session(session_id=session_id)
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
        interactive_cards: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        target = self._prepare_write_target()
        if target is not self:
            return target.append_chat_message(
                session_id=session_id,
                role=role,
                content=content,
                mode=mode,
                meta=meta,
                provider_used=provider_used,
                thinking=thinking,
                citations=citations,
                notes=notes,
                executed_scripts=executed_scripts,
                file_exports=file_exports,
                model_name=model_name,
                status=status,
                coverage=coverage,
                calculations=calculations,
                warnings=warnings,
                interactive_cards=interactive_cards,
            )
        sid = (session_id or "").strip() or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        clean_role = "user" if role == "user" else "assistant"
        clean_status = str(status or "completed").strip() or "completed"
        clean_cards = list(interactive_cards or [])
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.append_chat_message(
                    session_id=session_id,
                    role=role,
                    content=content,
                    mode=mode,
                    meta=meta,
                    provider_used=provider_used,
                    thinking=thinking,
                    citations=citations,
                    notes=notes,
                    executed_scripts=executed_scripts,
                    file_exports=file_exports,
                    model_name=model_name,
                    status=status,
                    coverage=coverage,
                    calculations=calculations,
                    warnings=warnings,
                    interactive_cards=interactive_cards,
                )
            sess = self._conn.execute(
                "SELECT id, title, title_source, title_locked, mode, model_name FROM chat_sessions WHERE id = ?",
                (sid,),
            ).fetchone()
            if not sess:
                init_title = self._derive_chat_title(content) if clean_role == "user" else "Yeni sohbet"
                self._conn.execute(
                    "INSERT INTO chat_sessions (id, title, title_source, title_locked, mode, model_name, created_at, updated_at) VALUES (?, ?, 'provisional', 0, ?, ?, ?, ?)",
                    (sid, init_title, (mode or "assistant"), model_name, now, now),
                )
            else:
                new_title = sess["title"]
                is_locked = bool(sess["title_locked"]) or str(sess["title_source"] or "") == "user"
                if (
                    clean_role == "user"
                    and not is_locked
                    and (not new_title or new_title == "Yeni sohbet")
                ):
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
                    status, coverage_json, calculations_json, warnings_json, interactive_cards_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    json.dumps(clean_cards, ensure_ascii=False),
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
            "interactive_cards": clean_cards,
            "created_at": now,
        }

    def update_chat_message_cards(
        self,
        message_id: int,
        interactive_cards: list[dict[str, Any]],
        status: Optional[str] = None,
    ) -> bool:
        target = self._prepare_write_target()
        if target is not self:
            return target.update_chat_message_cards(message_id, interactive_cards, status=status)
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.update_chat_message_cards(message_id, interactive_cards, status=status)
            if status is not None:
                cur = self._conn.execute(
                    "UPDATE chat_messages SET interactive_cards_json = ?, status = ? WHERE id = ?",
                    (json.dumps(interactive_cards or [], ensure_ascii=False), str(status), int(message_id)),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE chat_messages SET interactive_cards_json = ? WHERE id = ?",
                    (json.dumps(interactive_cards or [], ensure_ascii=False), int(message_id)),
                )
            self._conn.commit()
            return cur.rowcount > 0

    def get_recent_chat_history(self, session_id: str, limit_messages: int = 8) -> list[dict[str, str]]:
        sid = (session_id or "").strip()
        if not sid:
            return []
        rows = self._conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
            (sid, max(1, int(limit_messages))),
        ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def get_session_context_messages(
        self,
        session_id: str,
        limit_messages: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Yalnızca ilgili oturuma ait yapısal mesaj geçmişini (atıflar, çıktılar ve soru kartları dahil) kronolojik sırada döner."""
        sid = (session_id or "").strip()
        if not sid:
            return []
        if limit_messages is not None and int(limit_messages) > 0:
            rows = self._conn.execute(
                """
                SELECT id, role, content, citations_json, coverage_json, calculations_json,
                       file_exports_json, interactive_cards_json, status, created_at
                FROM chat_messages
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (sid, max(1, int(limit_messages))),
            ).fetchall()
            ordered_rows = list(reversed(rows))
        else:
            rows = self._conn.execute(
                """
                SELECT id, role, content, citations_json, coverage_json, calculations_json,
                       file_exports_json, interactive_cards_json, status, created_at
                FROM chat_messages
                WHERE session_id = ?
                ORDER BY id ASC
                """,
                (sid,),
            ).fetchall()
            ordered_rows = list(rows)
        items: list[dict[str, Any]] = []
        for r in ordered_rows:
            r_keys = r.keys() if hasattr(r, "keys") else ()
            items.append(
                {
                    "id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "citations": self._json_loads_list(r["citations_json"]),
                    "coverage": self._json_loads_dict(r["coverage_json"]),
                    "calculations": self._json_loads_list(r["calculations_json"]),
                    "file_exports": self._json_loads_list(r["file_exports_json"]) if "file_exports_json" in r_keys else [],
                    "interactive_cards": self._json_loads_list(r["interactive_cards_json"]) if "interactive_cards_json" in r_keys else [],
                    "status": r["status"] or "completed",
                    "created_at": r["created_at"],
                }
            )
        return items

    def list_session_document_drafts(self, session_id: str) -> list[dict[str, Any]]:
        """Verilen oturuma (`session_id`) ait tüm resmî/genel belge taslaklarını kronolojik sırada döner."""
        sid = (session_id or "").strip()
        if not sid:
            return []
        rows = self._conn.execute(
            "SELECT * FROM official_document_drafts WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (sid,),
        ).fetchall()
        return [self._draft_row_to_dict(r) for r in rows]

    def list_session_document_questions(self, session_id: str) -> list[dict[str, Any]]:
        """Verilen oturuma (`session_id`) ait tüm soru kartlarını ve verilen yanıtları kronolojik sırada döner."""
        sid = (session_id or "").strip()
        if not sid:
            return []
        rows = self._conn.execute(
            "SELECT * FROM official_document_questions WHERE session_id = ? ORDER BY created_at ASC, rowid ASC",
            (sid,),
        ).fetchall()
        return [self._question_row_to_dict(r) for r in rows]

    # =========================================================================
    # Kurum Profilleri (Resmî Belge Düzenleyen Firma ve Yetkili Bilgileri)
    # =========================================================================

    @staticmethod
    def _org_profile_row_to_dict(row: Any) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "legal_name": str(row["legal_name"] or "").strip(),
            "address": str(row["address"] or "").strip(),
            "signatory_name": str(row["signatory_name"] or "").strip(),
            "signatory_title": str(row["signatory_title"] or "").strip(),
            "require_tc_kimlik": bool(row["require_tc_kimlik"]),
            "is_default": bool(row["is_default"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_organization_profiles(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM organization_profiles ORDER BY is_default DESC, id ASC"
        ).fetchall()
        return [self._org_profile_row_to_dict(r) for r in rows]

    def get_organization_profile(self, profile_id: int) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM organization_profiles WHERE id = ?",
            (int(profile_id),),
        ).fetchone()
        return self._org_profile_row_to_dict(row) if row else None

    def create_organization_profile(
        self,
        legal_name: str,
        address: str = "",
        signatory_name: str = "",
        signatory_title: str = "",
        require_tc_kimlik: bool = False,
        is_default: bool = False,
    ) -> dict[str, Any]:
        target = self._prepare_write_target()
        if target is not self:
            return target.create_organization_profile(
                legal_name=legal_name,
                address=address,
                signatory_name=signatory_name,
                signatory_title=signatory_title,
                require_tc_kimlik=require_tc_kimlik,
                is_default=is_default,
            )
        clean_name = " ".join((legal_name or "").strip().split())
        if not clean_name:
            raise ValueError("Kurumun tam ticari unvanı boş olamaz.")
        now = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.create_organization_profile(
                    legal_name=legal_name,
                    address=address,
                    signatory_name=signatory_name,
                    signatory_title=signatory_title,
                    require_tc_kimlik=require_tc_kimlik,
                    is_default=is_default,
                )
            if is_default:
                self._conn.execute("UPDATE organization_profiles SET is_default = 0")
            cur = self._conn.execute(
                """
                INSERT INTO organization_profiles (
                    legal_name, address, signatory_name, signatory_title,
                    require_tc_kimlik, is_default, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_name,
                    (address or "").strip(),
                    " ".join((signatory_name or "").strip().split()),
                    " ".join((signatory_title or "").strip().split()),
                    1 if require_tc_kimlik else 0,
                    1 if is_default else 0,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            pid = int(cur.lastrowid)
        return self.get_organization_profile(pid) or {}

    def update_organization_profile(
        self,
        profile_id: int,
        legal_name: Optional[str] = None,
        address: Optional[str] = None,
        signatory_name: Optional[str] = None,
        signatory_title: Optional[str] = None,
        require_tc_kimlik: Optional[bool] = None,
        is_default: Optional[bool] = None,
    ) -> Optional[dict[str, Any]]:
        target = self._prepare_write_target()
        if target is not self:
            return target.update_organization_profile(
                profile_id=profile_id,
                legal_name=legal_name,
                address=address,
                signatory_name=signatory_name,
                signatory_title=signatory_title,
                require_tc_kimlik=require_tc_kimlik,
                is_default=is_default,
            )
        existing = self.get_organization_profile(profile_id)
        if not existing:
            return None
        new_name = " ".join((legal_name if legal_name is not None else existing["legal_name"]).strip().split())
        if not new_name:
            raise ValueError("Kurumun tam ticari unvanı boş olamaz.")
        new_addr = (address if address is not None else existing["address"]).strip()
        new_sig_name = " ".join((signatory_name if signatory_name is not None else existing["signatory_name"]).strip().split())
        new_sig_title = " ".join((signatory_title if signatory_title is not None else existing["signatory_title"]).strip().split())
        new_req_tc = bool(require_tc_kimlik) if require_tc_kimlik is not None else bool(existing["require_tc_kimlik"])
        new_def = bool(is_default) if is_default is not None else bool(existing["is_default"])
        now = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.update_organization_profile(
                    profile_id=profile_id,
                    legal_name=legal_name,
                    address=address,
                    signatory_name=signatory_name,
                    signatory_title=signatory_title,
                    require_tc_kimlik=require_tc_kimlik,
                    is_default=is_default,
                )
            if new_def:
                self._conn.execute("UPDATE organization_profiles SET is_default = 0 WHERE id != ?", (int(profile_id),))
            self._conn.execute(
                """
                UPDATE organization_profiles
                SET legal_name = ?, address = ?, signatory_name = ?, signatory_title = ?,
                    require_tc_kimlik = ?, is_default = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_name,
                    new_addr,
                    new_sig_name,
                    new_sig_title,
                    1 if new_req_tc else 0,
                    1 if new_def else 0,
                    now,
                    int(profile_id),
                ),
            )
            self._conn.commit()
        return self.get_organization_profile(profile_id)

    def delete_organization_profile(self, profile_id: int) -> bool:
        target = self._prepare_write_target()
        if target is not self:
            return target.delete_organization_profile(profile_id)
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.delete_organization_profile(profile_id)
            cur = self._conn.execute("DELETE FROM organization_profiles WHERE id = ?", (int(profile_id),))
            self._conn.commit()
            return cur.rowcount > 0

    # =========================================================================
    # Kalıcı Resmî Belge Taslakları ve Etkileşimli Soru Kartları
    # =========================================================================

    def _draft_row_to_dict(self, row: Any) -> dict[str, Any]:
        return {
            "document_id": str(row["document_id"]),
            "task_id": str(row["task_id"]),
            "session_id": row["session_id"],
            "document_type": str(row["document_type"] or "official_letter"),
            "user_request": str(row["user_request"] or ""),
            "status": str(row["status"] or "collecting"),
            "fields": self._json_loads_dict(row["fields_json"]),
            "provenance": self._json_loads_dict(row["provenance_json"]),
            "options_context": self._json_loads_dict(row["options_context_json"]),
            "citations": self._json_loads_list(row["citations_json"]),
            "pdf_export": self._json_loads_dict(row["pdf_export_json"]) if row["pdf_export_json"] else None,
            "save_to_desktop": bool(row["save_to_desktop"]),
            "require_tc_kimlik": bool(row["require_tc_kimlik"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _question_row_to_dict(self, row: Any) -> dict[str, Any]:
        return {
            "question_id": str(row["question_id"]),
            "document_id": str(row["document_id"]),
            "task_id": str(row["task_id"]),
            "session_id": row["session_id"],
            "field_id": str(row["field_id"]),
            "prompt_text": str(row["prompt_text"]),
            "field_label": str(row["field_label"]),
            "options": self._json_loads_list(row["options_json"]),
            "allow_free_text": bool(row["allow_free_text"]),
            "free_text_placeholder": str(row["free_text_placeholder"] or ""),
            "is_sensitive": bool(row["is_sensitive"]),
            "status": str(row["status"] or "pending"),
            "display_answer": row["display_answer"],
            "answered_source": row["answered_source"],
            "idempotency_key": row["idempotency_key"],
            "response_payload": self._json_loads_dict(row["response_payload_json"]) if row["response_payload_json"] else None,
            "message_id": row["message_id"],
            "created_at": row["created_at"],
            "answered_at": row["answered_at"],
        }

    def create_official_document_draft(
        self,
        *,
        document_id: str,
        task_id: str,
        session_id: Optional[str],
        document_type: str,
        user_request: str,
        status: str,
        fields: dict[str, Any],
        provenance: dict[str, Any],
        options_context: Optional[dict[str, Any]] = None,
        citations: Optional[list[dict[str, Any]]] = None,
        pdf_export: Optional[dict[str, Any]] = None,
        save_to_desktop: bool = False,
        require_tc_kimlik: bool = False,
    ) -> dict[str, Any]:
        target = self._prepare_write_target()
        if target is not self:
            return target.create_official_document_draft(
                document_id=document_id,
                task_id=task_id,
                session_id=session_id,
                document_type=document_type,
                user_request=user_request,
                status=status,
                fields=fields,
                provenance=provenance,
                options_context=options_context,
                citations=citations,
                pdf_export=pdf_export,
                save_to_desktop=save_to_desktop,
                require_tc_kimlik=require_tc_kimlik,
            )
        now = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.create_official_document_draft(
                    document_id=document_id,
                    task_id=task_id,
                    session_id=session_id,
                    document_type=document_type,
                    user_request=user_request,
                    status=status,
                    fields=fields,
                    provenance=provenance,
                    options_context=options_context,
                    citations=citations,
                    pdf_export=pdf_export,
                    save_to_desktop=save_to_desktop,
                    require_tc_kimlik=require_tc_kimlik,
                )
            self._conn.execute(
                """
                INSERT INTO official_document_drafts (
                    document_id, task_id, session_id, document_type, user_request, status,
                    fields_json, provenance_json, options_context_json, citations_json,
                    pdf_export_json, save_to_desktop, require_tc_kimlik, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    task_id,
                    session_id,
                    document_type,
                    user_request,
                    status,
                    json.dumps(fields or {}, ensure_ascii=False),
                    json.dumps(provenance or {}, ensure_ascii=False),
                    json.dumps(options_context or {}, ensure_ascii=False),
                    json.dumps(citations or [], ensure_ascii=False),
                    json.dumps(pdf_export, ensure_ascii=False) if pdf_export else None,
                    1 if save_to_desktop else 0,
                    1 if require_tc_kimlik else 0,
                    now,
                    now,
                ),
            )
            self._conn.commit()
        return self.get_official_document_draft(document_id) or {}

    def get_official_document_draft(self, document_id: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM official_document_drafts WHERE document_id = ?",
            (str(document_id),),
        ).fetchone()
        return self._draft_row_to_dict(row) if row else None

    def update_official_document_draft(
        self,
        document_id: str,
        *,
        status: Optional[str] = None,
        fields: Optional[dict[str, Any]] = None,
        provenance: Optional[dict[str, Any]] = None,
        options_context: Optional[dict[str, Any]] = None,
        citations: Optional[list[dict[str, Any]]] = None,
        pdf_export: Optional[dict[str, Any]] = None,
        require_tc_kimlik: Optional[bool] = None,
    ) -> Optional[dict[str, Any]]:
        target = self._prepare_write_target()
        if target is not self:
            return target.update_official_document_draft(
                document_id,
                status=status,
                fields=fields,
                provenance=provenance,
                options_context=options_context,
                citations=citations,
                pdf_export=pdf_export,
                require_tc_kimlik=require_tc_kimlik,
            )
        existing = self.get_official_document_draft(document_id)
        if not existing:
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.update_official_document_draft(
                    document_id,
                    status=status,
                    fields=fields,
                    provenance=provenance,
                    options_context=options_context,
                    citations=citations,
                    pdf_export=pdf_export,
                    require_tc_kimlik=require_tc_kimlik,
                )
            self._conn.execute(
                """
                UPDATE official_document_drafts
                SET status = ?, fields_json = ?, provenance_json = ?, options_context_json = ?,
                    citations_json = ?, pdf_export_json = ?, require_tc_kimlik = ?, updated_at = ?
                WHERE document_id = ?
                """,
                (
                    status if status is not None else existing["status"],
                    json.dumps(fields if fields is not None else existing["fields"], ensure_ascii=False),
                    json.dumps(provenance if provenance is not None else existing["provenance"], ensure_ascii=False),
                    json.dumps(options_context if options_context is not None else existing["options_context"], ensure_ascii=False),
                    json.dumps(citations if citations is not None else existing["citations"], ensure_ascii=False),
                    json.dumps(pdf_export if pdf_export is not None else existing["pdf_export"], ensure_ascii=False)
                    if (pdf_export is not None or existing["pdf_export"] is not None)
                    else None,
                    1 if (require_tc_kimlik if require_tc_kimlik is not None else existing["require_tc_kimlik"]) else 0,
                    now,
                    str(document_id),
                ),
            )
            self._conn.commit()
        return self.get_official_document_draft(document_id)

    def create_official_document_question(
        self,
        *,
        question_id: str,
        document_id: str,
        task_id: str,
        session_id: Optional[str],
        field_id: str,
        prompt_text: str,
        field_label: str,
        options: list[dict[str, Any]],
        allow_free_text: bool = True,
        free_text_placeholder: str = "",
        is_sensitive: bool = False,
        message_id: Optional[int] = None,
    ) -> dict[str, Any]:
        target = self._prepare_write_target()
        if target is not self:
            return target.create_official_document_question(
                question_id=question_id,
                document_id=document_id,
                task_id=task_id,
                session_id=session_id,
                field_id=field_id,
                prompt_text=prompt_text,
                field_label=field_label,
                options=options,
                allow_free_text=allow_free_text,
                free_text_placeholder=free_text_placeholder,
                is_sensitive=is_sensitive,
                message_id=message_id,
            )
        now = datetime.now(timezone.utc).isoformat()
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.create_official_document_question(
                    question_id=question_id,
                    document_id=document_id,
                    task_id=task_id,
                    session_id=session_id,
                    field_id=field_id,
                    prompt_text=prompt_text,
                    field_label=field_label,
                    options=options,
                    allow_free_text=allow_free_text,
                    free_text_placeholder=free_text_placeholder,
                    is_sensitive=is_sensitive,
                    message_id=message_id,
                )
            self._conn.execute(
                """
                INSERT INTO official_document_questions (
                    question_id, document_id, task_id, session_id, field_id,
                    prompt_text, field_label, options_json, allow_free_text,
                    free_text_placeholder, is_sensitive, status, message_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    question_id,
                    document_id,
                    task_id,
                    session_id,
                    field_id,
                    prompt_text,
                    field_label,
                    json.dumps(options or [], ensure_ascii=False),
                    1 if allow_free_text else 0,
                    free_text_placeholder or "",
                    1 if is_sensitive else 0,
                    message_id,
                    now,
                ),
            )
            self._conn.commit()
        return self.get_official_document_question(question_id) or {}

    def get_official_document_question(self, question_id: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM official_document_questions WHERE question_id = ?",
            (str(question_id),),
        ).fetchone()
        return self._question_row_to_dict(row) if row else None

    def list_official_document_questions(self, document_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM official_document_questions WHERE document_id = ? ORDER BY created_at ASC, rowid ASC",
            (str(document_id),),
        ).fetchall()
        return [self._question_row_to_dict(r) for r in rows]

    def update_official_document_question(
        self,
        question_id: str,
        *,
        status: Optional[str] = None,
        display_answer: Optional[str] = None,
        answered_source: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        response_payload: Optional[dict[str, Any]] = None,
        message_id: Optional[int] = None,
        answered_at: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        target = self._prepare_write_target()
        if target is not self:
            return target.update_official_document_question(
                question_id,
                status=status,
                display_answer=display_answer,
                answered_source=answered_source,
                idempotency_key=idempotency_key,
                response_payload=response_payload,
                message_id=message_id,
                answered_at=answered_at,
            )
        existing = self.get_official_document_question(question_id)
        if not existing:
            return None
        with self._write_lock:
            self._check_profile_switch_write_gate()
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                return retarget.update_official_document_question(
                    question_id,
                    status=status,
                    display_answer=display_answer,
                    answered_source=answered_source,
                    idempotency_key=idempotency_key,
                    response_payload=response_payload,
                    message_id=message_id,
                    answered_at=answered_at,
                )
            self._conn.execute(
                """
                UPDATE official_document_questions
                SET status = ?, display_answer = ?, answered_source = ?,
                    idempotency_key = ?, response_payload_json = ?,
                    message_id = ?, answered_at = ?
                WHERE question_id = ?
                """,
                (
                    status if status is not None else existing["status"],
                    display_answer if display_answer is not None else existing["display_answer"],
                    answered_source if answered_source is not None else existing["answered_source"],
                    idempotency_key if idempotency_key is not None else existing["idempotency_key"],
                    json.dumps(response_payload, ensure_ascii=False)
                    if response_payload is not None
                    else (
                        json.dumps(existing["response_payload"], ensure_ascii=False)
                        if existing["response_payload"] is not None
                        else None
                    ),
                    message_id if message_id is not None else existing["message_id"],
                    answered_at if answered_at is not None else existing["answered_at"],
                    str(question_id),
                ),
            )
            self._conn.commit()
        return self.get_official_document_question(question_id)

    # ------------------------------------------------------------------
    # Kanıtlı Toplu Araştırma: Sayfalı Katalog Okuma & Geçici Görev Deposu
    # ------------------------------------------------------------------

    def count_accessible_documents(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM documents WHERE is_deleted = 0"
        ).fetchone()
        return int(row["cnt"] if row else 0)

    def list_accessible_documents_page(
        self,
        *,
        after_doc_id: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(1000, int(limit)))
        rows = self._conn.execute(
            """
            SELECT
                d.id AS doc_id,
                d.file_path,
                d.file_name,
                d.extension,
                d.category,
                d.size_bytes,
                d.sha256 AS doc_sha256,
                d.modified_at,
                d.health_status,
                d.confidentiality,
                d.status_detail,
                d.page_or_sheet_count,
                d.is_indexed,
                d.indexed_at,
                dv.id AS version_id,
                dv.version_number,
                COALESCE(dv.sha256, d.sha256) AS sha256
            FROM documents d
            LEFT JOIN document_versions dv
              ON dv.doc_id = d.id AND dv.is_active = 1
            WHERE d.is_deleted = 0 AND d.id > ?
            ORDER BY d.id ASC
            LIMIT ?
            """,
            (int(after_doc_id), safe_limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_document_chunks_page(
        self,
        doc_id: int,
        version_id: Optional[int] = None,
        *,
        after_chunk_index: int = -1,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(500, int(limit)))
        if version_id is not None:
            rows = self._conn.execute(
                """
                SELECT * FROM chunks
                WHERE doc_id = ? AND version_id = ? AND chunk_index > ?
                ORDER BY chunk_index ASC, id ASC
                LIMIT ?
                """,
                (int(doc_id), int(version_id), int(after_chunk_index), safe_limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM chunks
                WHERE doc_id = ? AND chunk_index > ?
                  AND (
                    version_id IS NULL
                    OR version_id IN (SELECT id FROM document_versions WHERE doc_id = ? AND is_active = 1)
                  )
                ORDER BY chunk_index ASC, id ASC
                LIMIT ?
                """,
                (int(doc_id), int(after_chunk_index), int(doc_id), safe_limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_document_cells_page(
        self,
        doc_id: int,
        version_id: Optional[int] = None,
        *,
        after_id: int = 0,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(2000, int(limit)))
        if version_id is not None:
            rows = self._conn.execute(
                """
                SELECT * FROM cells
                WHERE doc_id = ? AND (version_id = ? OR version_id IS NULL) AND id > ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(doc_id), int(version_id), int(after_id), safe_limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM cells
                WHERE doc_id = ? AND id > ?
                  AND (
                    version_id IS NULL
                    OR version_id IN (SELECT id FROM document_versions WHERE doc_id = ? AND is_active = 1)
                  )
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(doc_id), int(after_id), int(doc_id), safe_limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def search_fts5_doc_ids(
        self,
        queries: Sequence[str],
        *,
        limit: int = 2000,
    ) -> dict[int, float]:
        """Toplu aday keşfi için FTS5 üzerinden belge ID ve skor haritası döner (50 sınırı yok)."""
        safe_limit = max(1, min(10000, int(limit)))
        scores: dict[int, float] = {}
        cur = self._conn.cursor()
        for raw_q in queries:
            q_str = str(raw_q or "").strip()
            if not q_str:
                continue
            tokens = [
                re.sub(r'[^a-z0-9çğıöşü_-]', '', tok.lower())
                for tok in re.split(r"\s+", q_str)
                if len(tok.strip()) >= 2
            ]
            tokens = [t for t in tokens if len(t) >= 2]
            if not tokens:
                continue
            fts_parts: list[str] = []
            for tok in tokens[:12]:
                norm_t = normalize_turkish(tok)
                if tok.isdigit() and len(tok) >= 3:
                    fts_parts.append(f'"{tok}"')
                else:
                    fts_parts.append(f'"{tok}"*')
                    if norm_t and norm_t != tok:
                        fts_parts.append(f'"{norm_t}"*')
            if not fts_parts:
                continue
            expr = " OR ".join(dict.fromkeys(fts_parts))
            try:
                rows = cur.execute(
                    """
                    SELECT c.doc_id, MIN(bm25(chunks_fts)) AS best_bm25
                    FROM chunks_fts
                    JOIN chunks c ON chunks_fts.rowid = c.id
                    JOIN documents d ON c.doc_id = d.id
                    WHERE chunks_fts MATCH ? AND d.is_deleted = 0
                      AND (
                        c.version_id IS NULL
                        OR c.version_id IN (SELECT id FROM document_versions WHERE is_active = 1)
                      )
                    GROUP BY c.doc_id
                    ORDER BY best_bm25 ASC
                    LIMIT ?
                    """,
                    (expr, safe_limit),
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for r in rows:
                did = int(r["doc_id"])
                bm_val = abs(float(r["best_bm25"] or 0.0))
                sc = round(1.0 + bm_val * 0.05, 4)
                if sc > scores.get(did, 0.0):
                    scores[did] = sc
        return scores

    def search_cells_doc_ids(
        self,
        tokens: Sequence[str],
        *,
        limit: int = 2000,
    ) -> dict[int, float]:
        """Excel hücreleri ve sütun başlıklarında token araması yaparak belge ID'lerini döner."""
        clean_tokens: list[str] = []
        for t in tokens:
            s = str(t or "").strip().lower()
            if len(s) >= 2:
                clean_tokens.append(s)
                nt = normalize_turkish(s)
                if nt and nt != s:
                    clean_tokens.append(nt)
        clean_tokens = list(dict.fromkeys(clean_tokens))[:24]
        if not clean_tokens:
            return {}
        safe_limit = max(1, min(10000, int(limit)))
        likes = " OR ".join(
            ["(LOWER(COALESCE(cl.raw_value, '')) LIKE ? OR LOWER(COALESCE(cl.column_header, '')) LIKE ?)"]
            * len(clean_tokens)
        )
        params: list[Any] = []
        for tok in clean_tokens:
            pat = f"%{tok}%"
            params.extend([pat, pat])
        params.append(safe_limit)
        rows = self._conn.execute(
            f"""
            SELECT cl.doc_id, COUNT(*) AS hit_cnt
            FROM cells cl
            JOIN documents d ON d.id = cl.doc_id
            WHERE d.is_deleted = 0
              AND (
                cl.version_id IS NULL
                OR cl.version_id IN (SELECT id FROM document_versions WHERE is_active = 1)
              )
              AND ({likes})
            GROUP BY cl.doc_id
            ORDER BY hit_cnt DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return {int(r["doc_id"]): round(1.0 + min(5.0, float(r["hit_cnt"]) * 0.1), 4) for r in rows}

    @staticmethod
    def _bulk_plan_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for j_col, out_col, default_val in (
            ("filters_json", "filters", {}),
            ("requested_columns_json", "requested_columns", []),
            ("dataset_json", "dataset", None),
            ("output_file_json", "output_file", None),
        ):
            raw_v = d.get(j_col)
            if raw_v:
                try:
                    d[out_col] = json.loads(raw_v)
                except ValueError:
                    d[out_col] = default_val
            else:
                d[out_col] = default_val
        return d

    def create_bulk_research_plan(
        self,
        *,
        task_id: str,
        session_id: Optional[str],
        user_request: str,
        entity_type: str,
        inclusion_criterion: str,
        criterion_label: str,
        filters: Optional[dict[str, Any]] = None,
        requested_columns: Optional[list[dict[str, str]]] = None,
        output_type: str = "xlsx",
        status: str = "planning",
        phase: str = "plan",
        data_snapshot_at: Optional[str] = None,
        total_accessible_docs: int = 0,
        clarification_question_id: Optional[str] = None,
        clarification_document_id: Optional[str] = None,
    ) -> dict[str, Any]:
        target = self._prepare_write_target()
        if target is not self:
            return target.create_bulk_research_plan(
                task_id=task_id,
                session_id=session_id,
                user_request=user_request,
                entity_type=entity_type,
                inclusion_criterion=inclusion_criterion,
                criterion_label=criterion_label,
                filters=filters,
                requested_columns=requested_columns,
                output_type=output_type,
                status=status,
                phase=phase,
                data_snapshot_at=data_snapshot_at,
                total_accessible_docs=total_accessible_docs,
                clarification_question_id=clarification_question_id,
                clarification_document_id=clarification_document_id,
            )
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic():
            self._conn.execute(
                """
                INSERT INTO bulk_research_plans (
                    task_id, session_id, user_request, entity_type,
                    inclusion_criterion, criterion_label, filters_json,
                    requested_columns_json, output_type, status, phase,
                    data_snapshot_at, total_accessible_docs,
                    clarification_question_id, clarification_document_id,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    entity_type = excluded.entity_type,
                    inclusion_criterion = excluded.inclusion_criterion,
                    criterion_label = excluded.criterion_label,
                    filters_json = excluded.filters_json,
                    requested_columns_json = excluded.requested_columns_json,
                    output_type = excluded.output_type,
                    status = excluded.status,
                    phase = excluded.phase,
                    updated_at = excluded.updated_at
                """,
                (
                    str(task_id),
                    session_id,
                    str(user_request),
                    str(entity_type),
                    str(inclusion_criterion),
                    str(criterion_label),
                    json.dumps(filters or {}, ensure_ascii=False),
                    json.dumps(requested_columns or [], ensure_ascii=False),
                    str(output_type or "xlsx"),
                    str(status),
                    str(phase),
                    str(data_snapshot_at or now),
                    int(total_accessible_docs or 0),
                    clarification_question_id,
                    clarification_document_id,
                    now,
                    now,
                ),
            )
        return self.get_bulk_research_plan(task_id) or {}

    def get_bulk_research_plan(self, task_id: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM bulk_research_plans WHERE task_id = ?",
            (str(task_id),),
        ).fetchone()
        return self._bulk_plan_row_to_dict(row) if row else None

    def update_bulk_research_plan(
        self,
        task_id: str,
        **kwargs: Any,
    ) -> Optional[dict[str, Any]]:
        target = self._prepare_write_target()
        if target is not self:
            return target.update_bulk_research_plan(task_id, **kwargs)
        existing = self.get_bulk_research_plan(task_id)
        if not existing:
            return None
        now = datetime.now(timezone.utc).isoformat()
        col_map: dict[str, Any] = {}
        direct_fields = (
            "entity_type",
            "inclusion_criterion",
            "criterion_label",
            "output_type",
            "status",
            "phase",
            "data_snapshot_at",
            "total_accessible_docs",
            "candidate_docs_total",
            "scanned_docs_count",
            "unreadable_docs_count",
            "re_search_count",
            "inspected_records_count",
            "dataset_version",
            "clarification_question_id",
            "clarification_document_id",
            "error_message",
            "finished_at",
        )
        for fld in direct_fields:
            if fld in kwargs:
                col_map[fld] = kwargs[fld]
        if "filters" in kwargs:
            col_map["filters_json"] = json.dumps(kwargs["filters"] or {}, ensure_ascii=False)
        if "requested_columns" in kwargs:
            col_map["requested_columns_json"] = json.dumps(kwargs["requested_columns"] or [], ensure_ascii=False)
        if "dataset" in kwargs:
            ds_val = kwargs["dataset"]
            col_map["dataset_json"] = json.dumps(ds_val, ensure_ascii=False) if ds_val is not None else None
        if "output_file" in kwargs:
            of_val = kwargs["output_file"]
            col_map["output_file_json"] = json.dumps(of_val, ensure_ascii=False) if of_val is not None else None
        col_map["updated_at"] = now
        assignments = ", ".join(f"{k} = ?" for k in col_map.keys())
        params = list(col_map.values()) + [str(task_id)]
        with self.atomic():
            self._conn.execute(
                f"UPDATE bulk_research_plans SET {assignments} WHERE task_id = ?",
                tuple(params),
            )
        return self.get_bulk_research_plan(task_id)

    def upsert_bulk_document_queue(
        self,
        task_id: str,
        items: Sequence[dict[str, Any]],
    ) -> int:
        if not items:
            return 0
        target = self._prepare_write_target()
        if target is not self:
            return target.upsert_bulk_document_queue(task_id, items)
        now = datetime.now(timezone.utc).isoformat()
        inserted = 0
        with self.atomic():
            for it in items:
                cur = self._conn.execute(
                    """
                    INSERT INTO bulk_document_queue (
                        task_id, doc_id, version_id, sha256, file_name,
                        health_status, discovery_source, priority_score,
                        scan_status, last_offset, total_units, extracted_count,
                        locations_summary, error_reason, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(task_id, doc_id) DO NOTHING
                    """,
                    (
                        str(task_id),
                        int(it["doc_id"]),
                        it.get("version_id"),
                        it.get("sha256"),
                        str(it.get("file_name") or ""),
                        str(it.get("health_status") or "healthy"),
                        str(it.get("discovery_source") or "scan"),
                        float(it.get("priority_score") or 0.0),
                        str(it.get("scan_status") or "pending"),
                        int(it.get("last_offset") or 0),
                        int(it.get("total_units") or 0),
                        int(it.get("extracted_count") or 0),
                        str(it.get("locations_summary") or ""),
                        it.get("error_reason"),
                        now,
                    ),
                )
                if cur.rowcount and cur.rowcount > 0:
                    inserted += int(cur.rowcount)
        return inserted

    def update_bulk_queue_item(
        self,
        task_id: str,
        doc_id: int,
        *,
        scan_status: Optional[str] = None,
        last_offset: Optional[int] = None,
        total_units: Optional[int] = None,
        extracted_count: Optional[int] = None,
        locations_summary: Optional[str] = None,
        error_reason: Optional[str] = None,
        version_id: Optional[int] = None,
    ) -> None:
        target = self._prepare_write_target()
        if target is not self:
            target.update_bulk_queue_item(
                task_id,
                doc_id,
                scan_status=scan_status,
                last_offset=last_offset,
                total_units=total_units,
                extracted_count=extracted_count,
                locations_summary=locations_summary,
                error_reason=error_reason,
                version_id=version_id,
            )
            return
        fields: dict[str, Any] = {"updated_at": datetime.now(timezone.utc).isoformat()}
        if scan_status is not None:
            fields["scan_status"] = str(scan_status)
        if last_offset is not None:
            fields["last_offset"] = int(last_offset)
        if total_units is not None:
            fields["total_units"] = int(total_units)
        if extracted_count is not None:
            fields["extracted_count"] = int(extracted_count)
        if locations_summary is not None:
            fields["locations_summary"] = str(locations_summary)
        if error_reason is not None:
            fields["error_reason"] = str(error_reason)
        if version_id is not None:
            fields["version_id"] = int(version_id)
        assignments = ", ".join(f"{k} = ?" for k in fields.keys())
        params = list(fields.values()) + [str(task_id), int(doc_id)]
        with self.atomic():
            self._conn.execute(
                f"UPDATE bulk_document_queue SET {assignments} WHERE task_id = ? AND doc_id = ?",
                tuple(params),
            )

    def list_bulk_queue_items(
        self,
        task_id: str,
        *,
        scan_status: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        if scan_status is not None:
            rows = self._conn.execute(
                """
                SELECT * FROM bulk_document_queue
                WHERE task_id = ? AND scan_status = ?
                ORDER BY doc_id ASC
                """,
                (str(task_id), str(scan_status)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM bulk_document_queue
                WHERE task_id = ?
                ORDER BY doc_id ASC
                """,
                (str(task_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_bulk_entity_candidate(
        self,
        task_id: str,
        *,
        candidate_key: str,
        display_name: str,
        entity_type: str,
        distinguishing_context: str = "",
        status: str = "candidate",
        status_label: str = "",
        reason: str = "",
        fields: Optional[dict[str, Any]] = None,
        pass2_checked: int = 0,
    ) -> None:
        target = self._prepare_write_target()
        if target is not self:
            target.upsert_bulk_entity_candidate(
                task_id,
                candidate_key=candidate_key,
                display_name=display_name,
                entity_type=entity_type,
                distinguishing_context=distinguishing_context,
                status=status,
                status_label=status_label,
                reason=reason,
                fields=fields,
                pass2_checked=pass2_checked,
            )
            return
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic():
            self._conn.execute(
                """
                INSERT INTO bulk_entity_candidates (
                    task_id, candidate_key, display_name, entity_type,
                    distinguishing_context, status, status_label, reason,
                    fields_json, pass2_checked, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, candidate_key) DO UPDATE SET
                    display_name = excluded.display_name,
                    entity_type = excluded.entity_type,
                    distinguishing_context = excluded.distinguishing_context,
                    status = excluded.status,
                    status_label = excluded.status_label,
                    reason = excluded.reason,
                    fields_json = excluded.fields_json,
                    pass2_checked = excluded.pass2_checked,
                    updated_at = excluded.updated_at
                """,
                (
                    str(task_id),
                    str(candidate_key),
                    str(display_name),
                    str(entity_type),
                    str(distinguishing_context or ""),
                    str(status),
                    str(status_label or ""),
                    str(reason or ""),
                    json.dumps(fields or {}, ensure_ascii=False),
                    int(pass2_checked or 0),
                    now,
                ),
            )

    def list_bulk_entity_candidates(self, task_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM bulk_entity_candidates WHERE task_id = ? ORDER BY id ASC",
            (str(task_id),),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["fields"] = json.loads(d.get("fields_json") or "{}")
            except ValueError:
                d["fields"] = {}
            out.append(d)
        return out

    def upsert_bulk_evidence_record(
        self,
        task_id: str,
        *,
        evidence_fingerprint: str,
        candidate_key: str,
        doc_id: int,
        version_id: Optional[int],
        file_name: str,
        location_label: str,
        page_number: Optional[int] = None,
        sheet_name: Optional[str] = None,
        row_index: Optional[int] = None,
        section_title: Optional[str] = None,
        role_in_doc: str = "participant",
        fact_type: str = "record",
        fact_value: str = "",
        event_date: str = "",
        expiry_date: str = "",
        project_or_site: str = "",
        company_name: str = "",
        is_signed: Optional[bool] = None,
        is_template_or_blank: bool = False,
        excerpt: str = "",
    ) -> bool:
        target = self._prepare_write_target()
        if target is not self:
            return target.upsert_bulk_evidence_record(
                task_id,
                evidence_fingerprint=evidence_fingerprint,
                candidate_key=candidate_key,
                doc_id=doc_id,
                version_id=version_id,
                file_name=file_name,
                location_label=location_label,
                page_number=page_number,
                sheet_name=sheet_name,
                row_index=row_index,
                section_title=section_title,
                role_in_doc=role_in_doc,
                fact_type=fact_type,
                fact_value=fact_value,
                event_date=event_date,
                expiry_date=expiry_date,
                project_or_site=project_or_site,
                company_name=company_name,
                is_signed=is_signed,
                is_template_or_blank=is_template_or_blank,
                excerpt=excerpt,
            )
        now = datetime.now(timezone.utc).isoformat()
        signed_int: Optional[int] = None if is_signed is None else (1 if is_signed else 0)
        with self.atomic():
            cur = self._conn.execute(
                """
                INSERT INTO bulk_evidence_records (
                    task_id, evidence_fingerprint, candidate_key, doc_id,
                    version_id, file_name, location_label, page_number,
                    sheet_name, row_index, section_title, role_in_doc,
                    fact_type, fact_value, event_date, expiry_date,
                    project_or_site, company_name, is_signed,
                    is_template_or_blank, excerpt, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, evidence_fingerprint) DO NOTHING
                """,
                (
                    str(task_id),
                    str(evidence_fingerprint),
                    str(candidate_key),
                    int(doc_id),
                    version_id,
                    str(file_name),
                    str(location_label),
                    page_number,
                    sheet_name,
                    row_index,
                    section_title,
                    str(role_in_doc or "participant"),
                    str(fact_type or "record"),
                    str(fact_value or ""),
                    str(event_date or ""),
                    str(expiry_date or ""),
                    str(project_or_site or ""),
                    str(company_name or ""),
                    signed_int,
                    1 if is_template_or_blank else 0,
                    str(excerpt or "")[:400],
                    now,
                ),
            )
        return bool(cur.rowcount and cur.rowcount > 0)

    def list_bulk_evidence_records(
        self,
        task_id: str,
        *,
        candidate_key: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        if candidate_key is not None:
            rows = self._conn.execute(
                """
                SELECT * FROM bulk_evidence_records
                WHERE task_id = ? AND candidate_key = ?
                ORDER BY doc_id ASC, id ASC
                """,
                (str(task_id), str(candidate_key)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM bulk_evidence_records
                WHERE task_id = ?
                ORDER BY doc_id ASC, id ASC
                """,
                (str(task_id),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if d.get("is_signed") is not None:
                d["is_signed"] = bool(d["is_signed"])
            d["is_template_or_blank"] = bool(d.get("is_template_or_blank"))
            out.append(d)
        return out

    def cleanup_bulk_temporary_queues(self, task_id: str) -> None:
        """Görev tamamlandığında geçici metin pasajlarını kısaltıp inceleme kuyruğunu temizler; kaynak referanslarını korur."""
        target = self._prepare_write_target()
        if target is not self:
            target.cleanup_bulk_temporary_queues(task_id)
            return
        with self.atomic():
            self._conn.execute(
                """
                UPDATE bulk_evidence_records
                SET excerpt = SUBSTR(excerpt, 1, 180)
                WHERE task_id = ? AND LENGTH(excerpt) > 180
                """,
                (str(task_id),),
            )
            self._conn.execute(
                """
                DELETE FROM bulk_document_queue
                WHERE task_id = ? AND scan_status = 'done' AND extracted_count = 0
                """,
                (str(task_id),),
            )

    def register_close_hook(self, fn: Any) -> None:
        if fn not in self._close_hooks:
            self._close_hooks.append(fn)

    def close(self) -> None:
        self._is_closed = True
        for fn in list(self._close_hooks):
            try:
                fn()
            except Exception:
                pass
        self._close_hooks.clear()
        self._conn.close()

