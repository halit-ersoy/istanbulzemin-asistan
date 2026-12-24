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
import logging
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Self, Sequence, cast

from models.settings_model import DEFAULT_DEEP_ANALYSIS_MODEL
from models.schemas import (
    BaselineQualityReport,
    DocumentProfileCard,
    DocumentRelationRecord,
    DocumentSection,
    ExtractedCell,
    ExtractedChunk,
    ExtractedFactRecord,
    FileHealthStatus,
    FileInventoryRecord,
    JobStatus,
    ProcessingJobRecord,
    SearchHit,
    SectionProfileCard,
    SourceTraceabilityChain,
)


TURKISH_CHAR_MAP = str.maketrans(
    "çğıöşüÇĞİÖŞÜâîûÂÎÛ",
    "cgiosuCGIOSUaiuAIU",
)

logger = logging.getLogger(__name__)


def normalize_turkish(text: str) -> str:
    """Arama tutarlılığı için Türkçe karakterleri ASCII karşılıklarıyla normalize eder."""
    return text.translate(TURKISH_CHAR_MAP).replace("\u0307", "").lower()


class CatalogBusyError(sqlite3.OperationalError):
    """SQLite yazma kilidi geçici süre boyunca serbest kalmadığında fırlatılır."""


DatabaseBusyError = CatalogBusyError


def is_sqlite_lock_error(exc: BaseException) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    if code in {5, 6, 261, 517}:  # SQLITE_BUSY / SQLITE_LOCKED ve alt kodları
        return True
    msg = str(exc).lower()
    return (
        "database is locked" in msg
        or "database schema is locked" in msg
        or "database table is locked" in msg
        or "sqlite_busy" in msg
        or "sqlite_locked" in msg
    )


class CatalogCursor(sqlite3.Cursor):
    def _ensure_open(self) -> None:
        if getattr(self.connection, "_closed", False):
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")

    @property
    def _lock(self) -> threading.RLock:
        return cast("CatalogConnection", self.connection).operation_lock

    def execute(self, *args: Any, **kwargs: Any) -> Self:
        with self._lock:
            self._ensure_open()
            super().execute(*args, **kwargs)
            return self

    def executemany(self, *args: Any, **kwargs: Any) -> Self:
        with self._lock:
            self._ensure_open()
            super().executemany(*args, **kwargs)
            return self

    def executescript(self, *args: Any, **kwargs: Any) -> "CatalogCursor":
        with self._lock:
            self._ensure_open()
            super().executescript(*args, **kwargs)
            return self

    def fetchone(self) -> Any:
        with self._lock:
            self._ensure_open()
            return super().fetchone()

    def fetchall(self) -> list[Any]:
        with self._lock:
            self._ensure_open()
            return super().fetchall()

    def __next__(self) -> Any:
        with self._lock:
            self._ensure_open()
            return super().__next__()


class CatalogConnection(sqlite3.Connection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.atomic_depth = 0
        self._closed = False
        self.operation_lock = threading.RLock()

    def cursor(self, factory: Any = CatalogCursor) -> CatalogCursor:
        return cast(CatalogCursor, super().cursor(factory))

    def execute(self, *args: Any, **kwargs: Any) -> CatalogCursor:
        return self.cursor().execute(*args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> CatalogCursor:
        return self.cursor().executemany(*args, **kwargs)

    def executescript(self, *args: Any, **kwargs: Any) -> CatalogCursor:
        return self.cursor().executescript(*args, **kwargs)

    def commit(self) -> None:
        with self.operation_lock:
            if not self._closed and not self.atomic_depth:
                super().commit()

    def rollback(self) -> None:
        with self.operation_lock:
            if not self._closed:
                super().rollback()

    def close(self) -> None:
        with self.operation_lock:
            if not self._closed:
                self._closed = True
                super().close()


class CatalogModel:
    """SQLite katalog, 3 seviyeli RAPTOR hiyerarşik veri modeli, FTS5 ve iş kuyruğu katmanı."""

    @staticmethod
    def _row_dict(row: Any) -> dict[str, Any]:
        return dict(row)

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        self._conn: CatalogConnection = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=30,
            isolation_level=None,
            factory=CatalogConnection,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 30000;")
        self._write_lock = self._conn.operation_lock
        self._close_hooks: list[Any] = []
        self._is_closed = False
        self._reloaded_catalog: Optional["CatalogModel"] = None
        self._vector_store_ref: Optional[Any] = None
        self._bound_profile_file: Optional[Path] = None
        self._bound_profile_name: Optional[str] = None
        self._lock_metrics_guard = threading.Lock()
        self._lock_events: deque[dict[str, Any]] = deque(maxlen=256)
        self._active_write_tx: Optional[dict[str, Any]] = None
        self._lock_total_tx = 0
        self._lock_total_wait_ms = 0.0
        self._lock_total_hold_ms = 0.0
        self._lock_max_wait_ms = 0.0
        self._lock_max_hold_ms = 0.0
        self._doc_path_index_lock = threading.RLock()
        self._doc_path_index_sig: Optional[tuple[Any, ...]] = None
        self._doc_path_index_rows: list[dict[str, Any]] = []
        self._doc_path_by_id: dict[int, dict[str, Any]] = {}
        self._doc_path_token_map: dict[str, list[int]] = {}
        self._doc_path_prefix_map: dict[str, list[int]] = {}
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
                owner_user_id TEXT,
                anon_token_hash TEXT,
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
                attachments_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id);

            CREATE TABLE IF NOT EXISTS answer_issue_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
                user_message_id INTEGER NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
                category TEXT NOT NULL CHECK(category IN ('wrong_document', 'wrong_value', 'incomplete_answer')),
                note TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected')),
                created_at TEXT NOT NULL,
                reviewed_at TEXT,
                reviewer_user_id TEXT,
                evaluation_question TEXT,
                expected_doc_id INTEGER,
                expected_answer TEXT,
                UNIQUE(message_id, category)
            );
            CREATE INDEX IF NOT EXISTS idx_answer_issue_reports_queue ON answer_issue_reports(status, id);

            CREATE TABLE IF NOT EXISTS chat_attachments (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                file_name TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                extension TEXT NOT NULL DEFAULT '',
                mime_type TEXT,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT NOT NULL DEFAULT '',
                health_status TEXT NOT NULL DEFAULT 'healthy',
                extracted_text TEXT NOT NULL DEFAULT '',
                preview TEXT NOT NULL DEFAULT '',
                page_or_sheet_count INTEGER NOT NULL DEFAULT 0,
                total_extracted_chars INTEGER NOT NULL DEFAULT 0,
                stored_chars INTEGER NOT NULL DEFAULT 0,
                text_truncated INTEGER NOT NULL DEFAULT 0,
                owner_user_id TEXT,
                anon_token_hash TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_attachments_session ON chat_attachments(session_id);

            CREATE TABLE IF NOT EXISTS chat_edit_contexts (
                session_id TEXT PRIMARY KEY,
                active_attachment_id TEXT,
                active_attachment_sha256 TEXT,
                file_name TEXT NOT NULL DEFAULT '',
                stored_path TEXT NOT NULL DEFAULT '',
                extension TEXT NOT NULL DEFAULT '',
                plan_json TEXT NOT NULL DEFAULT '{}',
                pending_clarification_json TEXT NOT NULL DEFAULT '{}',
                last_verified_export_json TEXT NOT NULL DEFAULT '{}',
                last_error_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_login_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                user_agent TEXT,
                ip_address TEXT,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires ON auth_sessions(expires_at);

            CREATE TABLE IF NOT EXISTS deleted_chat_sessions (
                session_id TEXT PRIMARY KEY,
                deleted_at TEXT NOT NULL
            );

            CREATE TRIGGER IF NOT EXISTS trg_prevent_deleted_chat_session_insert
            BEFORE INSERT ON chat_sessions
            WHEN EXISTS (SELECT 1 FROM deleted_chat_sessions WHERE session_id = NEW.id)
            BEGIN
                SELECT RAISE(ABORT, 'deleted_chat_session_tombstone');
            END;

            CREATE TRIGGER IF NOT EXISTS trg_prevent_deleted_chat_message_insert
            BEFORE INSERT ON chat_messages
            WHEN EXISTS (SELECT 1 FROM deleted_chat_sessions WHERE session_id = NEW.session_id)
            BEGIN
                SELECT RAISE(ABORT, 'deleted_chat_session_tombstone');
            END;
            """
        )
        self._conn.commit()
        self._migrate_phase012()
        from services.review_archive import install
        with self._conn:
            install(self._conn)
        self.ensure_default_index_version()
        self._ensure_profile_search_indexes()
        self._ensure_cells_search_index()
        self._ensure_mail_search_index()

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
            added_prod_method = "production_method" not in columns
            for col_name, col_def in (
                ("production_method", "TEXT NOT NULL DEFAULT 'draft'"),
                ("model_name", "TEXT"),
                ("model_digest", "TEXT"),
                ("prompt_version", "TEXT"),
                ("schema_version", "TEXT"),
                ("deep_think_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("failure_reason", "TEXT"),
            ):
                if col_name not in columns:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
            if added_prod_method:
                self._conn.execute(
                    f"UPDATE {table} SET production_method='legacy_unknown' WHERE analysis_state='model_generated' AND COALESCE(production_method, 'draft')='draft'"
                )
        fact_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(extracted_facts)")}
        for col_name, col_def in (
            ("index_version_id", "INTEGER"),
            ("run_id", "INTEGER"),
            ("entity_name", "TEXT"),
            ("event_name", "TEXT"),
            ("cell_ref", "TEXT"),
        ):
            if col_name not in fact_cols:
                self._conn.execute(f"ALTER TABLE extracted_facts ADD COLUMN {col_name} {col_def}")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_facts_ver_idx ON extracted_facts(version_id, index_version_id)")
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
            ("attachments_json", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if col_name not in chat_cols:
                self._conn.execute(f"ALTER TABLE chat_messages ADD COLUMN {col_name} {col_def}")
        sess_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(chat_sessions)")}
        for col_name, col_def in (
            ("title_source", "TEXT NOT NULL DEFAULT 'provisional'"),
            ("title_locked", "INTEGER NOT NULL DEFAULT 0"),
            ("owner_user_id", "TEXT"),
            ("anon_token_hash", "TEXT"),
        ):
            if col_name not in sess_cols:
                self._conn.execute(f"ALTER TABLE chat_sessions ADD COLUMN {col_name} {col_def}")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_sessions_owner_user ON chat_sessions(owner_user_id, updated_at)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_sessions_anon ON chat_sessions(anon_token_hash, updated_at)")
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS chat_attachments (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                file_name TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                extension TEXT NOT NULL DEFAULT '',
                mime_type TEXT,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT NOT NULL DEFAULT '',
                health_status TEXT NOT NULL DEFAULT 'healthy',
                extracted_text TEXT NOT NULL DEFAULT '',
                preview TEXT NOT NULL DEFAULT '',
                page_or_sheet_count INTEGER NOT NULL DEFAULT 0,
                total_extracted_chars INTEGER NOT NULL DEFAULT 0,
                stored_chars INTEGER NOT NULL DEFAULT 0,
                text_truncated INTEGER NOT NULL DEFAULT 0,
                owner_user_id TEXT,
                anon_token_hash TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_attachments_session ON chat_attachments(session_id);

            CREATE TABLE IF NOT EXISTS chat_edit_contexts (
                session_id TEXT PRIMARY KEY,
                active_attachment_id TEXT,
                active_attachment_sha256 TEXT,
                file_name TEXT NOT NULL DEFAULT '',
                stored_path TEXT NOT NULL DEFAULT '',
                extension TEXT NOT NULL DEFAULT '',
                plan_json TEXT NOT NULL DEFAULT '{}',
                pending_clarification_json TEXT NOT NULL DEFAULT '{}',
                last_verified_export_json TEXT NOT NULL DEFAULT '{}',
                last_error_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );
        """)
        att_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(chat_attachments)")}
        for col_name, col_def in (
            ("owner_user_id", "TEXT"),
            ("anon_token_hash", "TEXT"),
            ("total_extracted_chars", "INTEGER NOT NULL DEFAULT 0"),
            ("stored_chars", "INTEGER NOT NULL DEFAULT 0"),
            ("text_truncated", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in att_cols:
                self._conn.execute(f"ALTER TABLE chat_attachments ADD COLUMN {col_name} {col_def}")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_attachments_owner_user ON chat_attachments(owner_user_id)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_attachments_anon ON chat_attachments(anon_token_hash)")
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                full_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_login_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                user_agent TEXT,
                ip_address TEXT,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);
            CREATE INDEX IF NOT EXISTS idx_auth_sessions_expires ON auth_sessions(expires_at);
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
            CREATE TABLE IF NOT EXISTS chat_incidents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                incident_key TEXT NOT NULL UNIQUE,
                session_id TEXT NOT NULL CHECK(trim(session_id) <> ''),
                message_id INTEGER,
                task_id TEXT,
                kind TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ','now')),
                reviewed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_chat_incidents_review ON chat_incidents(reviewed_at, id);
            CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
            INSERT OR IGNORE INTO schema_migrations VALUES(2, datetime('now'));
            CREATE INDEX IF NOT EXISTS idx_sections_version ON sections(version_id);
            CREATE INDEX IF NOT EXISTS idx_chunks_section_version ON chunks(doc_id,version_id,section_id,chunk_index);
            CREATE INDEX IF NOT EXISTS idx_cells_doc_version ON cells(doc_id,version_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_identity ON processing_jobs(doc_id,version_id,index_version_id,section_db_id,job_type);
            CREATE INDEX IF NOT EXISTS idx_jobs_status_doc ON processing_jobs(status,doc_id,job_type,id);
            CREATE INDEX IF NOT EXISTS idx_jobs_ver_idx ON processing_jobs(version_id,index_version_id);
            CREATE INDEX IF NOT EXISTS idx_section_profiles_version ON section_profiles(doc_id,version_id);
            CREATE INDEX IF NOT EXISTS idx_section_profiles_ver_idx ON section_profiles(version_id,index_version_id);
            CREATE INDEX IF NOT EXISTS idx_document_profiles_ver_idx ON document_profiles(version_id,index_version_id);
            CREATE INDEX IF NOT EXISTS idx_facts_version ON extracted_facts(doc_id,version_id);
            CREATE INDEX IF NOT EXISTS idx_document_versions_doc ON document_versions(doc_id);
            CREATE INDEX IF NOT EXISTS idx_sections_doc ON sections(doc_id);
            CREATE INDEX IF NOT EXISTS idx_section_profiles_section_db ON section_profiles(section_db_id);
            CREATE INDEX IF NOT EXISTS idx_document_profiles_doc ON document_profiles(doc_id);
            CREATE INDEX IF NOT EXISTS idx_facts_chunk_id ON extracted_facts(chunk_id);
            CREATE INDEX IF NOT EXISTS idx_facts_section_db ON extracted_facts(section_db_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_section_db ON processing_jobs(section_db_id);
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
            CREATE TABLE IF NOT EXISTS person_field_table_jobs (
                task_id TEXT PRIMARY KEY,
                session_id TEXT,
                user_request TEXT NOT NULL,
                requested_field TEXT NOT NULL DEFAULT 'tc_kimlik_no',
                field_label TEXT NOT NULL DEFAULT 'T.C. Kimlik No',
                output_format TEXT NOT NULL DEFAULT 'table',
                status TEXT NOT NULL DEFAULT 'running',
                current_row_index INTEGER NOT NULL DEFAULT 0,
                total_rows INTEGER NOT NULL DEFAULT 0,
                checked_count INTEGER NOT NULL DEFAULT 0,
                verified_count INTEGER NOT NULL DEFAULT 0,
                clarification_document_id TEXT,
                clarification_question_id TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE TABLE IF NOT EXISTS person_field_table_rows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES person_field_table_jobs(task_id) ON DELETE CASCADE,
                row_index INTEGER NOT NULL,
                person_name TEXT NOT NULL,
                assigned_doc_id INTEGER,
                date_hint TEXT,
                sgk_hint TEXT,
                raw_row_text TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Kontrol edilmedi',
                field_value TEXT,
                value_source TEXT,
                source_doc_id INTEGER,
                source_version_id INTEGER,
                source_file_name TEXT,
                doc_type_label TEXT,
                read_scope_json TEXT NOT NULL DEFAULT '{}',
                candidates_json TEXT NOT NULL DEFAULT '[]',
                conflict_details_json TEXT NOT NULL DEFAULT '{}',
                clarification_question_id TEXT,
                error_reason TEXT,
                updated_at TEXT NOT NULL,
                UNIQUE(task_id, row_index)
            );
            CREATE INDEX IF NOT EXISTS idx_pft_rows_task ON person_field_table_rows(task_id, row_index);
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

        doc_cols = {
            r[1]
            for r in self._conn.execute("PRAGMA table_info(documents)").fetchall()
        }
        added_searchable_col = "searchable_version_id" not in doc_cols
        for col_name, col_def in (
            ("source_id", "TEXT"),
            ("vector_status", "TEXT NOT NULL DEFAULT 'unmeasured'"),
            ("vector_model", "TEXT"),
            ("vector_dim", "INTEGER"),
            ("vector_digest", "TEXT"),
            ("vector_points_expected", "INTEGER NOT NULL DEFAULT 0"),
            ("vector_points_written", "INTEGER NOT NULL DEFAULT 0"),
            ("vector_verified_at", "TEXT"),
            ("vector_error", "TEXT"),
            ("searchable_version_id", "INTEGER"),
        ):
            if col_name not in doc_cols:
                self._conn.execute(f"ALTER TABLE documents ADD COLUMN {col_name} {col_def}")
        if added_searchable_col:
            self._conn.execute(
                """
                UPDATE documents
                SET searchable_version_id = (
                    SELECT dv.id FROM document_versions dv
                    WHERE dv.doc_id = documents.id AND dv.is_active = 1
                    ORDER BY dv.version_number DESC LIMIT 1
                )
                WHERE searchable_version_id IS NULL
                  AND is_deleted = 0
                  AND is_indexed = 1
                  AND COALESCE(vector_status, 'unmeasured') NOT IN ('activation_pending', 'pending')
                """
            )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_vec_status ON documents(vector_status)"
        )

        ver_cols = {
            r[1]
            for r in self._conn.execute("PRAGMA table_info(document_versions)").fetchall()
        }
        for col_name, col_def in (
            ("vector_status", "TEXT NOT NULL DEFAULT 'unmeasured'"),
            ("vector_model", "TEXT"),
            ("vector_dim", "INTEGER"),
            ("vector_digest", "TEXT"),
            ("vector_points_expected", "INTEGER NOT NULL DEFAULT 0"),
            ("vector_points_written", "INTEGER NOT NULL DEFAULT 0"),
            ("vector_verified_at", "TEXT"),
            ("vector_error", "TEXT"),
            ("vector_collection", "TEXT"),
        ):
            if col_name not in ver_cols:
                self._conn.execute(f"ALTER TABLE document_versions ADD COLUMN {col_name} {col_def}")

        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS archive_sources (
                source_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                root_path TEXT NOT NULL UNIQUE,
                source_type TEXT NOT NULL DEFAULT 'local',
                read_only INTEGER NOT NULL DEFAULT 1,
                is_active INTEGER NOT NULL DEFAULT 1,
                watch_enabled INTEGER NOT NULL DEFAULT 1,
                watch_mode TEXT NOT NULL DEFAULT 'polling',
                max_detection_interval_sec REAL,
                status TEXT NOT NULL DEFAULT 'online',
                last_scan_at TEXT,
                last_success_scan_at TEXT,
                last_event_at TEXT,
                last_reconcile_at TEXT,
                last_error TEXT,
                stats_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_archive_sources_active ON archive_sources(is_active, source_id);

            CREATE TABLE IF NOT EXISTS archive_index_control (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                pause_reason TEXT NOT NULL CHECK (pause_reason IN ('', 'manual', 'schedule')),
                seed_collection TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS archive_runs (
                run_id TEXT PRIMARY KEY,
                run_kind TEXT NOT NULL,
                source_id TEXT,
                roots_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'discovering',
                discovery_complete INTEGER NOT NULL DEFAULT 0,
                discovered_files INTEGER NOT NULL DEFAULT 0,
                total_files INTEGER NOT NULL DEFAULT 0,
                processed_files INTEGER NOT NULL DEFAULT 0,
                succeeded_files INTEGER NOT NULL DEFAULT 0,
                unchanged_files INTEGER NOT NULL DEFAULT 0,
                skipped_files INTEGER NOT NULL DEFAULT 0,
                failed_files INTEGER NOT NULL DEFAULT 0,
                retry_pending_files INTEGER NOT NULL DEFAULT 0,
                late_added_files INTEGER NOT NULL DEFAULT 0,
                chunks_expected INTEGER NOT NULL DEFAULT 0,
                chunks_written INTEGER NOT NULL DEFAULT 0,
                current_file TEXT,
                current_stage TEXT,
                speed_files_per_sec REAL,
                eta_seconds REAL,
                eta_measured INTEGER NOT NULL DEFAULT 0,
                eta_note TEXT NOT NULL DEFAULT 'Henüz ölçülmedi',
                vector_profile_name TEXT,
                vector_model TEXT,
                vector_dim INTEGER,
                vector_digest TEXT,
                qdrant_verified INTEGER NOT NULL DEFAULT 0,
                deep_analysis_enqueued INTEGER NOT NULL DEFAULT 0,
                error_message TEXT,
                summary_json TEXT NOT NULL DEFAULT '{}',
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_archive_runs_status ON archive_runs(status, updated_at DESC);

            CREATE TABLE IF NOT EXISTS archive_run_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES archive_runs(run_id) ON DELETE CASCADE,
                source_id TEXT,
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                outcome TEXT NOT NULL DEFAULT 'pending',
                stage TEXT NOT NULL DEFAULT 'queued',
                health_status TEXT,
                vector_status TEXT,
                chunks_expected INTEGER NOT NULL DEFAULT 0,
                chunks_written INTEGER NOT NULL DEFAULT 0,
                error_message TEXT,
                wait_reason TEXT,
                doc_id INTEGER,
                version_id INTEGER,
                updated_at TEXT NOT NULL,
                UNIQUE(run_id, file_path)
            );
            CREATE INDEX IF NOT EXISTS idx_archive_run_files_run ON archive_run_files(run_id, outcome);

            CREATE TABLE IF NOT EXISTS archive_ingestion_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id TEXT NOT NULL,
                file_path TEXT NOT NULL UNIQUE,
                file_name TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT 'created',
                reason TEXT NOT NULL DEFAULT '',
                wait_reason TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'waiting_stable',
                stage TEXT NOT NULL DEFAULT 'queued',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                max_retries INTEGER NOT NULL DEFAULT 5,
                next_retry_at TEXT,
                stable_since TEXT,
                observed_size INTEGER NOT NULL DEFAULT -1,
                observed_mtime_ns INTEGER NOT NULL DEFAULT -1,
                observed_created_ns INTEGER NOT NULL DEFAULT -1,
                last_sha256 TEXT,
                last_error TEXT,
                run_id TEXT,
                doc_id INTEGER,
                version_id INTEGER,
                chunks_expected INTEGER NOT NULL DEFAULT 0,
                chunks_written INTEGER NOT NULL DEFAULT 0,
                first_seen_at TEXT NOT NULL,
                enqueued_at TEXT,
                started_at TEXT,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_ingest_queue_status ON archive_ingestion_queue(status, next_retry_at, updated_at);
            CREATE INDEX IF NOT EXISTS idx_ingest_queue_source ON archive_ingestion_queue(source_id, status);
            CREATE INDEX IF NOT EXISTS idx_documents_source_id ON documents(source_id, is_deleted);

            CREATE TABLE IF NOT EXISTS vector_cleanup_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                keep_version_id INTEGER NOT NULL,
                phase TEXT NOT NULL DEFAULT 'activate',
                desired_vector_status TEXT NOT NULL DEFAULT 'synced',
                status TEXT NOT NULL DEFAULT 'pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                next_retry_at TEXT,
                activated_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                UNIQUE(doc_id, keep_version_id)
            );
            CREATE INDEX IF NOT EXISTS idx_vector_cleanup_status ON vector_cleanup_jobs(status, updated_at);

            CREATE TABLE IF NOT EXISTS staged_vector_cleanups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id INTEGER NOT NULL,
                version_id INTEGER NOT NULL,
                collection_name TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT 'aborted_staging',
                status TEXT NOT NULL DEFAULT 'pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                next_retry_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                UNIQUE(doc_id, version_id, collection_name)
            );
            CREATE INDEX IF NOT EXISTS idx_staged_vec_cleanup_status ON staged_vector_cleanups(status, next_retry_at, updated_at);

            CREATE TABLE IF NOT EXISTS email_accounts (
                id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                email_address TEXT NOT NULL,
                provider_type TEXT NOT NULL DEFAULT 'imap_smtp',
                automation_mode TEXT NOT NULL DEFAULT 'draft_approval',
                enabled INTEGER NOT NULL DEFAULT 1,
                poll_interval_sec INTEGER NOT NULL DEFAULT 120,
                sync_limit INTEGER NOT NULL DEFAULT 500,
                config_json TEXT NOT NULL DEFAULT '{}',
                encrypted_credentials TEXT NOT NULL DEFAULT '',
                last_sync_at TEXT,
                last_sync_status TEXT NOT NULL DEFAULT 'idle',
                last_sync_message TEXT NOT NULL DEFAULT '',
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(owner_user_id, email_address)
            );
            CREATE INDEX IF NOT EXISTS idx_email_accounts_owner ON email_accounts(owner_user_id, updated_at);

            CREATE TABLE IF NOT EXISTS email_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL REFERENCES email_accounts(id) ON DELETE CASCADE,
                owner_user_id TEXT NOT NULL,
                folder_role TEXT NOT NULL,
                folder_name TEXT NOT NULL DEFAULT '',
                external_uid TEXT NOT NULL,
                message_id_header TEXT NOT NULL DEFAULT '',
                in_reply_to TEXT NOT NULL DEFAULT '',
                references_header TEXT NOT NULL DEFAULT '',
                thread_key TEXT NOT NULL DEFAULT '',
                sender_name TEXT NOT NULL DEFAULT '',
                sender_email TEXT NOT NULL DEFAULT '',
                recipient_emails_json TEXT NOT NULL DEFAULT '[]',
                cc_emails_json TEXT NOT NULL DEFAULT '[]',
                subject TEXT NOT NULL DEFAULT '',
                normalized_subject TEXT NOT NULL DEFAULT '',
                body_text TEXT NOT NULL DEFAULT '',
                snippet TEXT NOT NULL DEFAULT '',
                attachments_json TEXT NOT NULL DEFAULT '[]',
                attachment_insights_json TEXT NOT NULL DEFAULT '[]',
                link_insights_json TEXT NOT NULL DEFAULT '[]',
                headers_json TEXT NOT NULL DEFAULT '{}',
                sent_at TEXT NOT NULL DEFAULT '',
                sent_at_ts REAL NOT NULL DEFAULT 0.0,
                is_noreply INTEGER NOT NULL DEFAULT 0,
                is_read INTEGER NOT NULL DEFAULT 0,
                is_replied INTEGER NOT NULL DEFAULT 0,
                replied_by_account_id TEXT NOT NULL DEFAULT '',
                replied_by_email TEXT NOT NULL DEFAULT '',
                replied_by_name TEXT NOT NULL DEFAULT '',
                replied_at TEXT NOT NULL DEFAULT '',
                needs_reply INTEGER,
                triage_status TEXT NOT NULL DEFAULT 'new',
                triage_reason TEXT NOT NULL DEFAULT '',
                vector_synced INTEGER NOT NULL DEFAULT 0,
                embedding_model TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(account_id, folder_role, external_uid)
            );
            CREATE INDEX IF NOT EXISTS idx_email_msgs_owner_account ON email_messages(owner_user_id, account_id, sent_at_ts DESC);
            CREATE INDEX IF NOT EXISTS idx_email_msgs_thread ON email_messages(owner_user_id, thread_key, sent_at_ts ASC);
            CREATE INDEX IF NOT EXISTS idx_email_msgs_sender ON email_messages(owner_user_id, sender_email, sent_at_ts DESC);
            CREATE INDEX IF NOT EXISTS idx_email_msgs_triage ON email_messages(account_id, folder_role, triage_status, sent_at_ts DESC);

            CREATE TABLE IF NOT EXISTS email_drafts (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL REFERENCES email_accounts(id) ON DELETE CASCADE,
                owner_user_id TEXT NOT NULL,
                source_message_id INTEGER NOT NULL REFERENCES email_messages(id) ON DELETE CASCADE,
                recipient_email TEXT NOT NULL,
                cc_emails_json TEXT NOT NULL DEFAULT '[]',
                subject TEXT NOT NULL,
                body_text TEXT NOT NULL,
                initial_subject TEXT NOT NULL DEFAULT '',
                initial_body_text TEXT NOT NULL DEFAULT '',
                reasoning TEXT NOT NULL DEFAULT '',
                confidence REAL NOT NULL DEFAULT 0.0,
                urgency TEXT NOT NULL DEFAULT 'normal',
                sources_json TEXT NOT NULL DEFAULT '[]',
                attachments_json TEXT NOT NULL DEFAULT '[]',
                include_signature INTEGER NOT NULL DEFAULT 1,
                model_used TEXT NOT NULL DEFAULT '',
                provider_used TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending_approval',
                error_message TEXT,
                sent_message_id TEXT,
                sent_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_email_drafts_owner_status ON email_drafts(owner_user_id, status, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_email_drafts_source ON email_drafts(source_message_id);
            CREATE INDEX IF NOT EXISTS idx_email_drafts_account ON email_drafts(account_id);

            CREATE TABLE IF NOT EXISTS mail_oauth_apps (
                provider TEXT PRIMARY KEY,
                encrypted_config TEXT NOT NULL DEFAULT '',
                updated_by TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS email_tender_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL REFERENCES email_accounts(id) ON DELETE CASCADE,
                owner_user_id TEXT NOT NULL,
                source_message_id INTEGER NOT NULL UNIQUE REFERENCES email_messages(id) ON DELETE CASCADE,
                thread_key TEXT NOT NULL DEFAULT '',
                project_name TEXT NOT NULL DEFAULT '',
                company_name TEXT NOT NULL DEFAULT '',
                sender_name TEXT NOT NULL DEFAULT '',
                sender_email TEXT NOT NULL DEFAULT '',
                work_items_json TEXT NOT NULL DEFAULT '[]',
                deadline_at TEXT,
                deadline_ts REAL,
                deadline_source TEXT NOT NULL DEFAULT '',
                confidence REAL NOT NULL DEFAULT 0.0,
                manual_status TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                detected_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_email_tenders_owner_deadline ON email_tender_entries(owner_user_id, deadline_ts);
            CREATE INDEX IF NOT EXISTS idx_email_tenders_account_status ON email_tender_entries(account_id, manual_status, deadline_ts);

            CREATE TABLE IF NOT EXISTS email_account_profiles (
                account_id TEXT PRIMARY KEY REFERENCES email_accounts(id) ON DELETE CASCADE,
                owner_user_id TEXT NOT NULL,
                greeting_style TEXT NOT NULL DEFAULT '',
                closing_style TEXT NOT NULL DEFAULT '',
                signature_block TEXT NOT NULL DEFAULT '',
                signature_image_path TEXT NOT NULL DEFAULT '',
                signature_image_mime TEXT NOT NULL DEFAULT '',
                signature_image_name TEXT NOT NULL DEFAULT '',
                formality_level TEXT NOT NULL DEFAULT 'yarı-resmi',
                length_preference TEXT NOT NULL DEFAULT 'orta',
                tone_notes TEXT NOT NULL DEFAULT '',
                characteristic_phrases_json TEXT NOT NULL DEFAULT '[]',
                custom_rules TEXT NOT NULL DEFAULT '',
                learned_rules_json TEXT NOT NULL DEFAULT '[]',
                pinned_examples_json TEXT NOT NULL DEFAULT '[]',
                analysis_summary TEXT NOT NULL DEFAULT '',
                analyzed_sent_count INTEGER NOT NULL DEFAULT 0,
                auto_analyzed_at TEXT,
                manual_override INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS email_recipient_styles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL REFERENCES email_accounts(id) ON DELETE CASCADE,
                recipient_email TEXT NOT NULL,
                recipient_name TEXT NOT NULL DEFAULT '',
                last_greeting TEXT NOT NULL DEFAULT '',
                formality_hint TEXT NOT NULL DEFAULT '',
                sent_count INTEGER NOT NULL DEFAULT 1,
                last_sent_at TEXT,
                updated_at TEXT NOT NULL,
                UNIQUE(account_id, recipient_email)
            );
            CREATE INDEX IF NOT EXISTS idx_email_recip_styles_acc ON email_recipient_styles(account_id, sent_count DESC, last_sent_at DESC);

            CREATE TABLE IF NOT EXISTS email_draft_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL REFERENCES email_accounts(id) ON DELETE CASCADE,
                draft_id TEXT NOT NULL,
                source_message_id INTEGER,
                original_subject TEXT NOT NULL DEFAULT '',
                edited_subject TEXT NOT NULL DEFAULT '',
                original_body TEXT NOT NULL DEFAULT '',
                edited_body TEXT NOT NULL DEFAULT '',
                diff_summary TEXT NOT NULL DEFAULT '',
                learned_rule TEXT NOT NULL DEFAULT '',
                example_id TEXT NOT NULL DEFAULT '',
                rule_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_email_draft_fb_acc ON email_draft_feedback(account_id, created_at DESC);
        """)
        ingest_queue_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(archive_ingestion_queue)")
        }
        if "observed_created_ns" not in ingest_queue_columns:
            self._conn.execute(
                "ALTER TABLE archive_ingestion_queue ADD COLUMN observed_created_ns INTEGER NOT NULL DEFAULT -1"
            )
        self._conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_ingest_queue_file_recency
            ON archive_ingestion_queue(status, MAX(observed_mtime_ns, observed_created_ns) DESC, id)
        """)
        vc_cols = {
            r[1]
            for r in self._conn.execute("PRAGMA table_info(vector_cleanup_jobs)").fetchall()
        }
        for col_name, col_def in (
            ("phase", "TEXT NOT NULL DEFAULT 'activate'"),
            ("desired_vector_status", "TEXT NOT NULL DEFAULT 'synced'"),
            ("next_retry_at", "TEXT"),
            ("activated_at", "TEXT"),
        ):
            if col_name not in vc_cols:
                self._conn.execute(f"ALTER TABLE vector_cleanup_jobs ADD COLUMN {col_name} {col_def}")
        mail_acc_cols = {
            r[1]
            for r in self._conn.execute("PRAGMA table_info(email_accounts)").fetchall()
        }
        if "is_shared" not in mail_acc_cols:
            self._conn.execute("ALTER TABLE email_accounts ADD COLUMN is_shared INTEGER NOT NULL DEFAULT 0")
        mail_msg_cols = {
            r[1]
            for r in self._conn.execute("PRAGMA table_info(email_messages)").fetchall()
        }
        for col_name, col_def in (
            ("tender_scanned", "INTEGER NOT NULL DEFAULT 0"),
            ("attachment_insights_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("link_insights_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("replied_by_account_id", "TEXT NOT NULL DEFAULT ''"),
            ("replied_by_email", "TEXT NOT NULL DEFAULT ''"),
            ("replied_by_name", "TEXT NOT NULL DEFAULT ''"),
            ("replied_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in mail_msg_cols:
                self._conn.execute(f"ALTER TABLE email_messages ADD COLUMN {col_name} {col_def}")
        mail_draft_cols = {
            r[1]
            for r in self._conn.execute("PRAGMA table_info(email_drafts)").fetchall()
        }
        for col_name, col_def in (
            ("initial_subject", "TEXT NOT NULL DEFAULT ''"),
            ("initial_body_text", "TEXT NOT NULL DEFAULT ''"),
            ("attachments_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("include_signature", "INTEGER NOT NULL DEFAULT 1"),
        ):
            if col_name not in mail_draft_cols:
                self._conn.execute(f"ALTER TABLE email_drafts ADD COLUMN {col_name} {col_def}")
        mail_prof_cols = {
            r[1]
            for r in self._conn.execute("PRAGMA table_info(email_account_profiles)").fetchall()
        }
        for col_name, col_def in (
            ("learned_rules_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("signature_image_path", "TEXT NOT NULL DEFAULT ''"),
            ("signature_image_mime", "TEXT NOT NULL DEFAULT ''"),
            ("signature_image_name", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in mail_prof_cols:
                self._conn.execute(f"ALTER TABLE email_account_profiles ADD COLUMN {col_name} {col_def}")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_email_accounts_shared ON email_accounts(is_shared, enabled)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_email_msgs_message_id ON email_messages(message_id_header)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_email_msgs_in_reply_to ON email_messages(folder_role, in_reply_to)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_email_msgs_folder_subj ON email_messages(folder_role, normalized_subject, sent_at_ts DESC)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_email_msgs_tender_scan ON email_messages(account_id, folder_role, tender_scanned, sent_at_ts DESC)")
        self._conn.commit()
        self._migrate_chat_incidents_schema()

    def _table_exists(self, table_name: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        return row is not None

    def _rebuild_chat_incidents_table(self, session_col_def: str) -> None:
        """Rebuild chat_incidents with the given session_id column definition."""
        self._conn.execute("DROP TABLE IF EXISTS chat_incidents__new")
        self._conn.execute(
            f"""
            CREATE TABLE chat_incidents__new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                incident_key TEXT NOT NULL UNIQUE,
                {session_col_def},
                message_id INTEGER,
                task_id TEXT,
                kind TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%fZ','now')),
                reviewed_at TEXT
            )
            """
        )
        self._conn.execute(
            """
            INSERT INTO chat_incidents__new
                (id, incident_key, session_id, message_id, task_id, kind, created_at, reviewed_at)
            SELECT
                id, incident_key, session_id, message_id, task_id, kind, created_at, reviewed_at
            FROM chat_incidents
            """
        )
        self._conn.execute("DROP TABLE chat_incidents")
        self._conn.execute("ALTER TABLE chat_incidents__new RENAME TO chat_incidents")

    def _migrate_chat_incidents_schema(self) -> None:
        """Remove ON DELETE SET NULL on chat_incidents.session_id and recover legacy orphans."""
        if not self._table_exists("chat_incidents"):
            return
        with self.atomic("migrate_chat_incidents"):
            # Drop any legacy FK (e.g. ON DELETE SET NULL -> chat_sessions) before
            # backfilling orphan session_ids; otherwise PRAGMA foreign_keys=ON fails
            # when the parent chat_sessions row was already deleted.
            fk_rows = self._conn.execute("PRAGMA foreign_key_list(chat_incidents)").fetchall()
            if fk_rows:
                self._rebuild_chat_incidents_table("session_id TEXT")

            if self._table_exists("task_runs"):
                self._conn.execute(
                    """
                    UPDATE chat_incidents
                    SET session_id = (
                        SELECT tr.session_id
                        FROM task_runs tr
                        WHERE tr.task_id = chat_incidents.task_id
                          AND tr.session_id IS NOT NULL
                          AND trim(tr.session_id) <> ''
                        LIMIT 1
                    )
                    WHERE (session_id IS NULL OR trim(session_id) = '')
                      AND task_id IS NOT NULL
                      AND trim(task_id) <> ''
                      AND EXISTS (
                          SELECT 1 FROM task_runs tr
                          WHERE tr.task_id = chat_incidents.task_id
                            AND tr.session_id IS NOT NULL
                            AND trim(tr.session_id) <> ''
                      )
                    """
                )
            if self._table_exists("review_chat_messages"):
                self._conn.execute(
                    """
                    UPDATE chat_incidents
                    SET session_id = (
                        SELECT rcm.session_id
                        FROM review_chat_messages rcm
                        WHERE rcm.id = chat_incidents.message_id
                          AND rcm.session_id IS NOT NULL
                          AND trim(rcm.session_id) <> ''
                        LIMIT 1
                    )
                    WHERE (session_id IS NULL OR trim(session_id) = '')
                      AND message_id IS NOT NULL
                      AND EXISTS (
                          SELECT 1 FROM review_chat_messages rcm
                          WHERE rcm.id = chat_incidents.message_id
                            AND rcm.session_id IS NOT NULL
                            AND trim(rcm.session_id) <> ''
                      )
                    """
                )
            if self._table_exists("chat_messages"):
                self._conn.execute(
                    """
                    UPDATE chat_incidents
                    SET session_id = (
                        SELECT cm.session_id
                        FROM chat_messages cm
                        WHERE cm.id = chat_incidents.message_id
                          AND cm.session_id IS NOT NULL
                          AND trim(cm.session_id) <> ''
                        LIMIT 1
                    )
                    WHERE (session_id IS NULL OR trim(session_id) = '')
                      AND message_id IS NOT NULL
                      AND EXISTS (
                          SELECT 1 FROM chat_messages cm
                          WHERE cm.id = chat_incidents.message_id
                            AND cm.session_id IS NOT NULL
                            AND trim(cm.session_id) <> ''
                      )
                    """
                )
            if self._table_exists("review_chat_incidents"):
                self._conn.execute(
                    """
                    UPDATE chat_incidents
                    SET session_id = (
                        SELECT rci.session_id
                        FROM review_chat_incidents rci
                        WHERE rci.id = chat_incidents.id
                          AND rci.session_id IS NOT NULL
                          AND trim(rci.session_id) <> ''
                        LIMIT 1
                    )
                    WHERE (session_id IS NULL OR trim(session_id) = '')
                      AND EXISTS (
                          SELECT 1 FROM review_chat_incidents rci
                          WHERE rci.id = chat_incidents.id
                            AND rci.session_id IS NOT NULL
                            AND trim(rci.session_id) <> ''
                      )
                    """
                )

            table_info = self._conn.execute("PRAGMA table_info(chat_incidents)").fetchall()
            session_col = next((r for r in table_info if r[1] == "session_id"), None)
            session_notnull = bool(session_col and session_col[3])
            table_sql_row = self._conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='chat_incidents'"
            ).fetchone()
            table_sql = str(table_sql_row[0] or "") if table_sql_row else ""
            has_nonempty_check = "trim(session_id)" in table_sql.lower().replace(" ", "")
            remaining_orphans = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM chat_incidents WHERE session_id IS NULL OR trim(session_id) = ''"
                ).fetchone()[0]
            )
            if remaining_orphans > 0:
                logger.warning(
                    "chat_incidents tablosunda kurtarılamayan %d eski yetim kayıt tespit edildi.",
                    remaining_orphans,
                )

            # Unrecoverable legacy rows stay nullable so they remain detectable instead of disappearing.
            if remaining_orphans == 0 and (not session_notnull or not has_nonempty_check):
                self._rebuild_chat_incidents_table(
                    "session_id TEXT NOT NULL CHECK(trim(session_id) <> '')"
                )

            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_incidents_review ON chat_incidents(reviewed_at, id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_incidents_session ON chat_incidents(session_id, id)"
            )
            self._conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_chat_incidents_require_session_insert
                BEFORE INSERT ON chat_incidents
                WHEN NEW.session_id IS NULL OR trim(NEW.session_id) = ''
                BEGIN
                    SELECT RAISE(ABORT, 'chat_incidents.session_id must not be null or empty');
                END
                """
            )
            self._conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_chat_incidents_require_session_update
                BEFORE UPDATE OF session_id ON chat_incidents
                WHEN NEW.session_id IS NULL OR trim(NEW.session_id) = ''
                BEGIN
                    SELECT RAISE(ABORT, 'chat_incidents.session_id must not be null or empty');
                END
                """
            )

    def _ensure_mail_search_index(self) -> None:
        """E-posta geçmişi için Türkçe normalizasyonlu FTS5 arama tablosunu ve kullanıcı mail tercihlerini oluşturur."""
        self._conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS email_messages_fts
            USING fts5(
                msg_id UNINDEXED,
                account_id UNINDEXED,
                owner_user_id UNINDEXED,
                folder_role UNINDEXED,
                normalized_text,
                tokenize='unicode61'
            );
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS mail_user_preferences (
                owner_user_id TEXT PRIMARY KEY,
                default_draft_model TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            """
        )
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS mail_draft_sender_exclusions (
                owner_user_id TEXT NOT NULL,
                sender_email TEXT NOT NULL,
                PRIMARY KEY (owner_user_id, sender_email)
            );
            CREATE TABLE IF NOT EXISTS password_vault_entries (
                id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'other',
                target_name TEXT NOT NULL DEFAULT '',
                doc_id INTEGER,
                url TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                encrypted_secret TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                is_shared INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_vault_owner ON password_vault_entries(owner_user_id, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_vault_category ON password_vault_entries(category, updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_vault_shared ON password_vault_entries(is_shared, updated_at DESC);
            """
        )
        self._conn.commit()

    def _resolve_active_catalog(self) -> "CatalogModel":
        cur: CatalogModel = self
        seen: set[int] = set()
        while True:
            nxt = getattr(cur, "_reloaded_catalog", None)
            if not isinstance(nxt, CatalogModel) or id(cur) in seen:
                break
            seen.add(id(cur))
            cur = nxt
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

    def _commit_connection(self) -> None:
        sqlite3.Connection.commit(self._conn)

    @contextmanager
    def atomic(self, label: str = "tx"):
        """One file's metadata/content/profiles/jobs commit together or not at all."""
        self._check_profile_switch_write_gate()
        self._verify_bound_profile_still_active()
        wait_start = time.perf_counter()
        with self._write_lock:
            if getattr(self, "_is_closed", False):
                from services.profile_switch_service import ProfileSwitchInProgressError
                raise ProfileSwitchInProgressError(
                    f"Katalog bağlantısı profil değişimi nedeniyle kapatıldı ({self.db_path}); lütfen aktif profil üzerinden yeniden deneyin."
                )
            outer = self._conn.atomic_depth == 0
            acquired_t = wait_start
            wait_ms = 0.0
            tx_status = "committed"
            if outer:
                self._check_profile_switch_write_gate()
                self._verify_bound_profile_still_active()
                self._conn.execute("BEGIN IMMEDIATE")
                acquired_t = time.perf_counter()
                wait_ms = round((acquired_t - wait_start) * 1000.0, 2)
                with self._lock_metrics_guard:
                    self._active_write_tx = {
                        "label": str(label or "tx"),
                        "thread": threading.current_thread().name,
                        "started_at": datetime.now(timezone.utc).isoformat(),
                        "wait_ms": wait_ms,
                    }
            self._conn.atomic_depth += 1
            try:
                yield
            except BaseException:
                tx_status = "rolled_back"
                if outer:
                    self._conn.rollback()
                raise
            else:
                if outer:
                    try:
                        self._commit_connection()
                    except BaseException:
                        tx_status = "commit_error"
                        try:
                            self._conn.rollback()
                        except Exception:
                            pass
                        raise
            finally:
                self._conn.atomic_depth -= 1
                if outer:
                    hold_ms = round((time.perf_counter() - acquired_t) * 1000.0, 2)
                    with self._lock_metrics_guard:
                        self._active_write_tx = None
                        self._lock_total_tx += 1
                        self._lock_total_wait_ms += wait_ms
                        self._lock_total_hold_ms += hold_ms
                        if wait_ms > self._lock_max_wait_ms:
                            self._lock_max_wait_ms = wait_ms
                        if hold_ms > self._lock_max_hold_ms:
                            self._lock_max_hold_ms = hold_ms
                        self._lock_events.append(
                            {
                                "label": str(label or "tx"),
                                "wait_ms": wait_ms,
                                "hold_ms": hold_ms,
                                "status": tx_status,
                                "thread": threading.current_thread().name,
                                "recorded_at": datetime.now(timezone.utc).isoformat(),
                            }
                        )

    def get_write_lock_telemetry(self) -> dict[str, Any]:
        """Bellek içi yazma kilidi bekleme/tutma telemetrisini döndürür (salt okunur)."""
        with self._lock_metrics_guard:
            total = int(self._lock_total_tx)
            recent = list(self._lock_events)[-20:]
            avg_wait = round(self._lock_total_wait_ms / total, 2) if total else 0.0
            avg_hold = round(self._lock_total_hold_ms / total, 2) if total else 0.0
            active = dict(self._active_write_tx) if self._active_write_tx else None
            return {
                "total_transactions": total,
                "avg_wait_ms": avg_wait,
                "max_wait_ms": round(self._lock_max_wait_ms, 2),
                "avg_hold_ms": avg_hold,
                "max_hold_ms": round(self._lock_max_hold_ms, 2),
                "active_writer": active,
                "recent_transactions": recent,
            }

    def get_extraction(self, version_id: int) -> Optional[dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM source_extractions WHERE version_id=?", (version_id,)).fetchone()
        return self._row_dict(row) if row else None

    def get_version_hierarchy(self, doc_id: int, version_id: int) -> dict[str, list[dict[str, Any]]]:
        output: dict[str, list[dict[str, Any]]] = {}
        for table in ("sections", "document_profiles", "section_profiles", "extracted_facts"):
            output[table] = [
                self._row_dict(row)
                for row in self._conn.execute(
                    f"SELECT * FROM {table} WHERE doc_id=? AND version_id=? ORDER BY id",
                    (doc_id, version_id),
                )
            ]
        return output

    def get_document_versions(self, doc_id: int) -> list[dict[str, Any]]:
        return [
            self._row_dict(r)
            for r in self._conn.execute(
                "SELECT * FROM document_versions WHERE doc_id=? ORDER BY version_number DESC",
                (doc_id,),
            )
        ]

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
            version = self._row_dict(ver_row) if ver_row else None
        else:
            version = self.get_searchable_document_version(doc_id)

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
        sec_rows: list[dict[str, Any]] = [
            self._row_dict(r)
            for r in self._conn.execute(
                "SELECT * FROM sections WHERE doc_id = ? AND version_id = ? ORDER BY char_start, id",
                (int(doc_id), ver_id),
            ).fetchall()
        ]
        chunk_rows: list[dict[str, Any]] = [
            self._row_dict(r)
            for r in self._conn.execute(
                "SELECT * FROM chunks WHERE doc_id = ? AND version_id = ? ORDER BY chunk_index",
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
            safe_limit = max(200, min(36000, int(limit)))
        except (TypeError, ValueError):
            safe_limit = 8000

        raw_cursor_str = str(cursor or "").strip()
        row_cursor_offset = 0
        if raw_cursor_str.startswith("row:"):
            try:
                row_cursor_offset = max(0, int(raw_cursor_str.split(":", 1)[1].strip()))
            except ValueError:
                row_cursor_offset = 0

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
            if total_chars > 30000 and hasattr(self, "search_cells_rows"):
                has_doc_cells = self._conn.execute(
                    "SELECT 1 FROM cells WHERE doc_id = ? LIMIT 1",
                    (int(doc_id),),
                ).fetchone()
                if has_doc_cells is not None:
                    row_off = row_cursor_offset if raw_cursor_str.startswith("row:") else 0
                    cell_page = self.search_cells_rows(
                        q_str,
                        limit=max(20, min(100, safe_limit // 180)),
                        offset=row_off,
                        doc_id=int(doc_id),
                        version_id=canonical.get("version_id"),
                    )
                    matched_rows = cell_page.get("rows") or []
                    if matched_rows:
                        row_blocks: list[str] = []
                        used_c = 0
                        shown_n = 0
                        for mr in matched_rows:
                            r_txt = str(mr.get("text") or "").strip()
                            if not r_txt:
                                continue
                            if row_blocks and used_c + len(r_txt) + 2 > safe_limit:
                                break
                            row_blocks.append(r_txt)
                            used_c += len(r_txt) + 2
                            shown_n += 1
                        if row_blocks:
                            text_out = "\n".join(row_blocks)
                            tot_matched = int(cell_page.get("total_matched") or shown_n)
                            has_more_cells = (row_off + shown_n) < tot_matched
                            return {
                                **{k: canonical[k] for k in ("doc_id", "file_name", "file_path", "version_id", "version_number", "sha256", "source_kind", "has_snapshot")},
                                "found": True,
                                "text": text_out,
                                "content": text_out,
                                "total_chars": total_chars,
                                "char_start": 0,
                                "char_end": len(text_out),
                                "covered_chars": len(text_out),
                                "coverage_ratio": round(len(text_out) / max(1, total_chars), 4),
                                "covered_ranges": [[0, min(total_chars, len(text_out))]],
                                "has_more": has_more_cells,
                                "next_cursor": f"row:{row_off + shown_n}" if has_more_cells else None,
                                "is_complete_document": not has_more_cells and tot_matched == shown_n and row_off == 0,
                                "coverage_label": f"Tablo/Hücre sorgusu ({shown_n}/{tot_matched} eşleşen satır)",
                                "section_id": None,
                                "section_title": "Tablo/Hücre sorgusu",
                                "page_start": None,
                                "page_end": None,
                                "page_number": None,
                                "matched_ranges": [{"char_start": 0, "char_end": len(text_out), "page_number": None}],
                            }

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

            fast_token_pat: Optional[re.Pattern[str]] = None
            if total_chars > 50000 and q_tokens:
                tr_cls = {
                    "c": "[cç]", "g": "[gğ]", "i": "[iİıI\u0307]",
                    "o": "[oö]", "s": "[sş]", "u": "[uüû]", "a": "[aâ]",
                }
                pat_parts: list[str] = []
                for tok in q_tokens:
                    if not tok:
                        continue
                    pat_parts.append("".join(tr_cls.get(ch, re.escape(ch)) for ch in tok))
                if pat_parts:
                    fast_token_pat = re.compile("|".join(pat_parts), flags=re.IGNORECASE)

            scored_wins: list[tuple[float, int, int]] = []
            for w_start, w_end in windows:
                w_txt = full_text[w_start:w_end]
                if fast_token_pat is not None and not fast_token_pat.search(w_txt):
                    continue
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
        llm_model: str = DEFAULT_DEEP_ANALYSIS_MODEL,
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
        if getattr(self._conn, "atomic_depth", 0) == 0:
            self._conn.commit()
        return int(cur.lastrowid or 0)

    def get_current_index_version_id(self) -> int:
        """Aktif (`is_current = 1`) indeks/model sürümü kimliğini döner; yoksa varsayılanı oluşturur."""
        default_id = self.ensure_default_index_version()
        row = self._conn.execute(
            "SELECT id FROM index_versions WHERE is_current = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return int(row["id"]) if row else default_id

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
        return int(cur.lastrowid or 0)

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
        source_id: Optional[str] = None,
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
        resolved_source_id = source_id or self.resolve_source_id_for_path(record.path)
        initial_vec_status = "pending" if (is_indexable and (len(chunks) > 0 or sections)) else "not_applicable"

        existing = cur.execute(
            "SELECT id, sha256, is_indexed, is_deleted, source_id, searchable_version_id FROM documents WHERE file_path = ?",
            (record.path,),
        ).fetchone()

        if not force_reindex and existing and not existing["is_deleted"] and record.sha256 and existing["sha256"] == record.sha256 and existing["is_indexed"] == int(is_indexable):
            cur.execute(
                "UPDATE documents SET confidentiality = ?, health_status = ?, status_detail = ?, source_id = COALESCE(?, source_id) WHERE id = ?",
                (record.confidentiality.value, record.health_status.value, record.status_detail, resolved_source_id, existing["id"]),
            )
            self._conn.commit()
            return int(existing["id"])

        if existing:
            ex_dict = self._row_dict(existing)
            doc_id = int(ex_dict["id"])
            cur.execute("UPDATE documents SET is_deleted=0 WHERE id=?", (doc_id,))
            keep_fts_vid = ex_dict.get("searchable_version_id")
            if keep_fts_vid is not None:
                old_chunk_ids = [
                    r["id"]
                    for r in cur.execute(
                        "SELECT id FROM chunks WHERE doc_id = ? AND version_id != ?",
                        (doc_id, int(keep_fts_vid or 0)),
                    ).fetchall()
                ]
            else:
                old_chunk_ids = [
                    r["id"] for r in cur.execute("SELECT id FROM chunks WHERE doc_id = ?", (doc_id,)).fetchall()
                ]
            for i in range(0, len(old_chunk_ids), 500):
                batch_ids = old_chunk_ids[i : i + 500]
                placeholders = ",".join("?" for _ in batch_ids)
                cur.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({placeholders})", tuple(batch_ids))
            # Historical rows stay immutable. Only non-searchable stale entries are removed.
            cur.execute("UPDATE processing_jobs SET status='skipped', error_message='Yeni belge sürümü' WHERE doc_id=? AND status IN ('pending','failed')", (doc_id,))
            cur.execute("DELETE FROM document_relations WHERE source_doc_id=? OR target_doc_id=?", (doc_id, doc_id))
            cur.execute(
                """
                UPDATE documents
                SET file_name = ?, extension = ?, category = ?, size_bytes = ?,
                    sha256 = ?, modified_at = ?, health_status = ?, confidentiality = ?,
                    status_detail = ?, page_or_sheet_count = ?, is_indexed = ?, indexed_at = ?,
                    source_id = COALESCE(?, source_id),
                    searchable_version_id = CASE WHEN ? THEN searchable_version_id END,
                    vector_status = ?, vector_model = NULL, vector_dim = NULL, vector_digest = NULL,
                    vector_points_expected = ?, vector_points_written = 0, vector_verified_at = NULL, vector_error = NULL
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
                    resolved_source_id,
                    1 if is_indexable else 0,
                    initial_vec_status,
                    len(chunks) if is_indexable else 0,
                    doc_id,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO documents (
                    file_path, file_name, extension, category, size_bytes,
                    sha256, modified_at, health_status, confidentiality,
                    status_detail, page_or_sheet_count, is_indexed, indexed_at,
                    source_id, vector_status, vector_points_expected, vector_points_written
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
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
                    resolved_source_id,
                    initial_vec_status,
                    len(chunks) if is_indexable else 0,
                ),
            )
            doc_id = int(cur.lastrowid or 0)

        version_id = self._record_document_version(
            doc_id=doc_id,
            sha256=record.sha256,
            size_bytes=record.size_bytes,
            modified_at=record.modified_at,
            force_new=bool(existing),
        )
        cur.execute(
            "UPDATE document_versions SET vector_status = ?, vector_points_expected = ? WHERE id = ?",
            (initial_vec_status, len(chunks) if is_indexable else 0, version_id),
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
                chunk_id = int(cur.lastrowid or 0)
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

    def stage_document_version(
        self,
        record: FileInventoryRecord,
        chunks: list[ExtractedChunk],
        cells: list[ExtractedCell],
        embeddings: Optional[list[list[float]]] = None,
        sections: Optional[list[DocumentSection]] = None,
        force_reindex: bool = False,
        embedding_model: Optional[str] = None,
        source_id: Optional[str] = None,
        target_collection: Optional[str] = None,
    ) -> dict[str, Any]:
        """Faz 009: Yeni belge sürümünü eski etkin sürümü bozmadan 'staging' (is_active=0) olarak yazar.

        Arama/FTS5, searchable_version_id, aktif document_versions ve eski processing_jobs bu aşamada
        kesinlikle değiştirilmez; bu yalnızca kısa Micro-Tx 1 içinde çalışır.
        """
        is_indexable = record.health_status in (
            FileHealthStatus.HEALTHY,
            FileHealthStatus.PARTIAL_NEEDS_OCR,
        ) and (len(chunks) > 0 or len(cells) > 0)

        now_iso = datetime.now(timezone.utc).isoformat()
        clean_target_col = (str(target_collection or "").strip() or None)
        cur = self._conn.cursor()
        resolved_source_id = source_id or self.resolve_source_id_for_path(record.path)
        existing = cur.execute(
            "SELECT id, sha256, is_indexed, is_deleted, source_id, searchable_version_id FROM documents WHERE file_path = ?",
            (record.path,),
        ).fetchone()

        if (
            not force_reindex
            and existing
            and not existing["is_deleted"]
            and record.sha256
            and existing["sha256"] == record.sha256
            and existing["is_indexed"] == int(is_indexable)
        ):
            doc_id = int(existing["id"])
            cur.execute(
                "UPDATE documents SET confidentiality = ?, health_status = ?, status_detail = ?, source_id = COALESCE(?, source_id) WHERE id = ?",
                (record.confidentiality.value, record.health_status.value, record.status_detail, resolved_source_id, doc_id),
            )
            act_row = cur.execute(
                "SELECT id FROM document_versions WHERE doc_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 1",
                (doc_id,),
            ).fetchone()
            return {
                "doc_id": doc_id,
                "version_id": int(act_row["id"]) if act_row else None,
                "is_indexable": is_indexable,
                "is_new_doc": False,
                "unchanged": True,
            }

        is_new_doc = existing is None
        if existing:
            doc_id = int(existing["id"])
            next_ver = int(
                cur.execute(
                    "SELECT COALESCE(MAX(version_number), 0) + 1 FROM document_versions WHERE doc_id = ?",
                    (doc_id,),
                ).fetchone()[0]
            )
        else:
            cur.execute(
                """
                INSERT INTO documents (
                    file_path, file_name, extension, category, size_bytes,
                    sha256, modified_at, health_status, confidentiality,
                    status_detail, page_or_sheet_count, is_indexed, indexed_at,
                    source_id, vector_status, vector_points_expected, vector_points_written
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, 'staging', 0, 0)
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
                    resolved_source_id,
                ),
            )
            doc_id = int(cur.lastrowid or 0)
            next_ver = 1

        cur.execute(
            """
            INSERT INTO document_versions (
                doc_id, version_number, sha256, size_bytes, modified_at, recorded_at,
                is_active, vector_status, vector_points_expected, vector_collection
            ) VALUES (?, ?, ?, ?, ?, ?, 0, 'staging', ?, ?)
            """,
            (
                doc_id,
                next_ver,
                record.sha256 or "",
                record.size_bytes,
                record.modified_at or now_iso,
                now_iso,
                len(chunks) if is_indexable else 0,
                clean_target_col,
            ),
        )
        version_id = int(cur.lastrowid or 0)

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

            chunk_rows = []
            for idx, ch in enumerate(chunks):
                norm_txt = normalize_turkish(ch.text)
                emb_vec = embeddings[idx] if embeddings and idx < len(embeddings) else None
                emb_json = json.dumps(emb_vec) if emb_vec is not None else None
                emb_dim = len(emb_vec) if isinstance(emb_vec, list) and emb_vec else None
                emb_mdl = str(embedding_model) if (emb_vec is not None and embedding_model) else None
                chunk_rows.append(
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
                    )
                )
            if chunk_rows:
                cur.executemany(
                    """
                    INSERT INTO chunks (
                        doc_id, version_id, chunk_index, text, normalized_text,
                        char_start, char_end, page_number, section_title,
                        section_id, section_path, element_type, is_table,
                        embedding_json, embedding_model, embedding_dim
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    chunk_rows,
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

        return {
            "doc_id": doc_id,
            "version_id": version_id,
            "is_indexable": is_indexable,
            "is_new_doc": is_new_doc,
            "unchanged": False,
        }

    def commit_staged_document_version(
        self,
        doc_id: int,
        version_id: int,
        record: FileInventoryRecord,
        chunks: list[ExtractedChunk],
        is_indexable: bool,
        *,
        has_sections: bool = False,
        source_id: Optional[str] = None,
        vec_info: Optional[dict[str, Any]] = None,
    ) -> None:
        """Faz 009 Micro-Tx 2: Staged sürümü etkin sürüm olarak atomik biçimde katalogda devreye alır."""
        now_iso = datetime.now(timezone.utc).isoformat()
        cur = self._conn.cursor()
        resolved_source_id = source_id or self.resolve_source_id_for_path(record.path)
        initial_vec_status = "pending" if (is_indexable and (len(chunks) > 0 or has_sections)) else "not_applicable"

        existing = cur.execute(
            "SELECT searchable_version_id FROM documents WHERE id = ?",
            (int(doc_id),),
        ).fetchone()
        ex_map = self._row_dict(existing) if existing else {}
        keep_fts_vid = ex_map.get("searchable_version_id")
        if keep_fts_vid is not None:
            old_chunk_ids = [
                r["id"]
                for r in cur.execute(
                    "SELECT id FROM chunks WHERE doc_id = ? AND version_id != ? AND version_id != ?",
                    (int(doc_id), int(keep_fts_vid or 0), int(version_id)),
                ).fetchall()
            ]
        else:
            old_chunk_ids = [
                r["id"]
                for r in cur.execute(
                    "SELECT id FROM chunks WHERE doc_id = ? AND version_id != ?",
                    (int(doc_id), int(version_id)),
                ).fetchall()
            ]
        for i in range(0, len(old_chunk_ids), 500):
            batch_ids = old_chunk_ids[i : i + 500]
            placeholders = ",".join("?" for _ in batch_ids)
            cur.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({placeholders})", tuple(batch_ids))

        cur.execute(
            "UPDATE processing_jobs SET status='skipped', error_message='Yeni belge sürümü' WHERE doc_id=? AND version_id != ? AND status IN ('pending','failed')",
            (int(doc_id), int(version_id)),
        )
        cur.execute("DELETE FROM document_relations WHERE source_doc_id=? OR target_doc_id=?", (int(doc_id), int(doc_id)))

        cur.execute(
            """
            UPDATE documents
            SET file_name = ?, extension = ?, category = ?, size_bytes = ?,
                sha256 = ?, modified_at = ?, health_status = ?, confidentiality = ?,
                status_detail = ?, page_or_sheet_count = ?, is_indexed = ?, indexed_at = ?,
                is_deleted = 0,
                source_id = COALESCE(?, source_id),
                searchable_version_id = CASE WHEN ? THEN searchable_version_id END,
                vector_status = ?, vector_model = NULL, vector_dim = NULL, vector_digest = NULL,
                vector_points_expected = ?, vector_points_written = 0, vector_verified_at = NULL, vector_error = NULL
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
                resolved_source_id,
                1 if is_indexable else 0,
                initial_vec_status,
                len(chunks) if is_indexable else 0,
                int(doc_id),
            ),
        )

        cur.execute("UPDATE document_versions SET is_active = 0 WHERE doc_id = ? AND id != ?", (int(doc_id), int(version_id)))
        cur.execute(
            "UPDATE document_versions SET is_active = 1, vector_status = ?, vector_points_expected = ? WHERE id = ? AND doc_id = ?",
            (initial_vec_status, len(chunks) if is_indexable else 0, int(version_id), int(doc_id)),
        )

        if is_indexable:
            ver_chunks = cur.execute(
                """
                SELECT id, text, normalized_text, section_path, section_title
                FROM chunks
                WHERE doc_id = ? AND version_id = ?
                ORDER BY chunk_index
                """,
                (int(doc_id), int(version_id)),
            ).fetchall()
            fts_rows = [
                (
                    int(cr["id"]),
                    cr["text"],
                    cr["normalized_text"],
                    record.name,
                    cr["section_path"] or cr["section_title"] or "",
                )
                for cr in ver_chunks
            ]
            if fts_rows:
                cur.executemany(
                    "INSERT INTO chunks_fts (rowid, text, normalized_text, file_name, section_title) VALUES (?, ?, ?, ?, ?)",
                    fts_rows,
                )

        if vec_info and vec_info.get("_defer_enqueue_cleanup"):
            desired_vstat = str(vec_info.get("desired_vector_status") or vec_info.get("vector_status") or "synced")
            cur_vstat = str(vec_info.get("vector_status") or desired_vstat)
            if vec_info.get("enqueue_cleanup_job"):
                self.enqueue_vector_cleanup_job(
                    int(doc_id),
                    int(version_id),
                    phase=str(vec_info.get("_cleanup_phase") or "activate"),
                    desired_vector_status=desired_vstat,
                )
            self.record_document_vector_status(
                int(doc_id),
                int(version_id),
                vector_status=cur_vstat,
                vector_model=vec_info.get("vector_model"),
                vector_dim=vec_info.get("vector_dim"),
                vector_digest=vec_info.get("vector_digest"),
                points_expected=int(vec_info.get("points_expected") or 0),
                points_written=int(vec_info.get("points_written") or 0),
                vector_error=vec_info.get("vector_error"),
            )

    def _enqueue_staged_vector_cleanup_tx(
        self,
        doc_id: int,
        version_id: int,
        *,
        collection_name: Optional[str] = None,
        reason: str = "aborted_staging",
    ) -> None:
        """Aktif transaction içinde silinecek yarım kalmış Qdrant staging sürümünü kalıcı kaydeder."""
        now_iso = datetime.now(timezone.utc).isoformat()
        clean_col = str(collection_name or "").strip()
        self._conn.execute(
            """
            INSERT INTO staged_vector_cleanups (
                doc_id, version_id, collection_name, reason, status,
                attempt_count, next_retry_at, last_error, created_at, updated_at, completed_at
            ) VALUES (?, ?, ?, ?, 'pending', 0, NULL, NULL, ?, ?, NULL)
            ON CONFLICT(doc_id, version_id, collection_name) DO UPDATE SET
                reason = excluded.reason,
                status = 'pending',
                next_retry_at = NULL,
                last_error = NULL,
                updated_at = excluded.updated_at,
                completed_at = NULL
            """,
            (int(doc_id), int(version_id), clean_col, str(reason or "aborted_staging"), now_iso, now_iso),
        )

    def _cleanup_staged_version_rows(
        self,
        doc_id: int,
        version_id: int,
        *,
        enqueue_vector_cleanup: bool = True,
        reason: str = "aborted_staging",
    ) -> bool:
        """Aktif transaction içinde yalnızca 'staging' (is_active=0) durumundaki artık sürümü temizler."""
        cur = self._conn.cursor()
        vrow = cur.execute(
            "SELECT id, vector_collection FROM document_versions WHERE id = ? AND doc_id = ? AND is_active = 0 AND vector_status = 'staging'",
            (int(version_id), int(doc_id)),
        ).fetchone()
        if not vrow:
            return False
        if enqueue_vector_cleanup:
            v_col = vrow["vector_collection"] if "vector_collection" in vrow.keys() else None
            self._enqueue_staged_vector_cleanup_tx(
                int(doc_id),
                int(version_id),
                collection_name=v_col,
                reason=reason,
            )
        c_ids = [
            int(r["id"])
            for r in cur.execute(
                "SELECT id FROM chunks WHERE doc_id = ? AND version_id = ?",
                (int(doc_id), int(version_id)),
            ).fetchall()
        ]
        for i in range(0, len(c_ids), 500):
            batch_ids = c_ids[i : i + 500]
            ph = ",".join("?" for _ in batch_ids)
            cur.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({ph})", tuple(batch_ids))
        cur.execute("DELETE FROM extracted_facts WHERE doc_id = ? AND version_id = ?", (int(doc_id), int(version_id)))
        cur.execute("DELETE FROM document_profiles WHERE doc_id = ? AND version_id = ?", (int(doc_id), int(version_id)))
        cur.execute("DELETE FROM section_profiles WHERE doc_id = ? AND version_id = ?", (int(doc_id), int(version_id)))
        cur.execute("DELETE FROM processing_jobs WHERE doc_id = ? AND version_id = ?", (int(doc_id), int(version_id)))
        cur.execute("DELETE FROM source_extractions WHERE version_id = ?", (int(version_id),))
        cur.execute("DELETE FROM chunks WHERE doc_id = ? AND version_id = ?", (int(doc_id), int(version_id)))
        cur.execute("DELETE FROM cells WHERE doc_id = ? AND version_id = ?", (int(doc_id), int(version_id)))
        cur.execute("DELETE FROM sections WHERE doc_id = ? AND version_id = ?", (int(doc_id), int(version_id)))
        cur.execute(
            "DELETE FROM document_versions WHERE id = ? AND doc_id = ? AND is_active = 0 AND vector_status = 'staging'",
            (int(version_id), int(doc_id)),
        )
        rem = cur.execute("SELECT COUNT(*) FROM document_versions WHERE doc_id = ?", (int(doc_id),)).fetchone()[0]
        if int(rem or 0) == 0:
            cur.execute(
                "DELETE FROM documents WHERE id = ? AND vector_status = 'staging' AND is_indexed = 0",
                (int(doc_id),),
            )
        return True

    def cleanup_staged_document_version(
        self,
        doc_id: int,
        version_id: int,
        *,
        enqueue_vector_cleanup: bool = True,
        reason: str = "aborted_staging",
    ) -> bool:
        """Yarım kalmış staged belge sürümünü güvenli biçimde temizler (etkin sürümü korur)."""
        target = self._prepare_write_target()
        if target is not self:
            return target.cleanup_staged_document_version(
                doc_id,
                version_id,
                enqueue_vector_cleanup=enqueue_vector_cleanup,
                reason=reason,
            )
        with self.atomic(label="cleanup_staged_version"):
            return self._cleanup_staged_version_rows(
                int(doc_id),
                int(version_id),
                enqueue_vector_cleanup=enqueue_vector_cleanup,
                reason=reason,
            )

    def _get_doc_path_index_sig(self) -> tuple[Any, ...]:
        """Katalogdaki aktif/indekslenmiş belgelerin hafif sürüm imzasını döner."""
        cur = self._conn.cursor()
        sig_row = cur.execute(
            """
            SELECT COUNT(*) AS cnt,
                   COALESCE(MAX(id), 0) AS max_id,
                   COALESCE(SUM(CASE WHEN is_deleted = 0 THEN 1 ELSE 0 END), 0) AS active_cnt,
                   COALESCE(SUM(CASE WHEN is_deleted = 0 AND is_indexed = 1 THEN 1 ELSE 0 END), 0) AS idx_cnt,
                   COALESCE(SUM(COALESCE(searchable_version_id, 0)), 0) AS ver_sum
            FROM documents
            """
        ).fetchone()
        return (
            int(sig_row["cnt"]),
            int(sig_row["max_id"]),
            int(sig_row["active_cnt"]),
            int(sig_row["idx_cnt"]),
            int(sig_row["ver_sum"]),
        )

    def _ensure_doc_path_index_locked(self) -> None:
        sig = self._get_doc_path_index_sig()
        if self._doc_path_index_sig == sig:
            return
        cur = self._conn.cursor()
        rows = cur.execute(
            """
            SELECT id, file_name, file_path, extension, category, page_or_sheet_count, is_indexed, searchable_version_id
            FROM documents
            WHERE is_deleted = 0
            """
        ).fetchall()
        indexed_rows: list[dict[str, Any]] = []
        by_id: dict[int, dict[str, Any]] = {}
        token_map: dict[str, list[int]] = {}
        prefix_map: dict[str, list[int]] = {}
        for r in rows:
            did = int(r["id"])
            fn = str(r["file_name"] or "")
            fp = str(r["file_path"] or "")
            fn_norm = normalize_turkish(fn.lower())
            fp_norm = normalize_turkish(fp.lower())
            fn_words = frozenset(re.findall(r"[a-z0-9]+", fn_norm))
            fp_words = frozenset(re.findall(r"[a-z0-9]+", fp_norm))
            entry = {
                "id": did,
                "file_name": fn,
                "file_path": fp,
                "extension": r["extension"],
                "category": r["category"],
                "page_or_sheet_count": r["page_or_sheet_count"],
                "is_indexed": bool(r["is_indexed"]),
                "searchable_version_id": r["searchable_version_id"],
                "fn_norm": fn_norm,
                "fp_norm": fp_norm,
                "fn_words": fn_words,
                "fp_words": fp_words,
                "fp_compact": re.sub(r"[\s/\\_-]+", "", fp_norm),
            }
            indexed_rows.append(entry)
            by_id[did] = entry
            all_words = fn_words | fp_words
            for w in all_words:
                token_map.setdefault(w, []).append(did)
                if len(w) >= 5:
                    prefix_map.setdefault(w[:5], []).append(did)
        self._doc_path_index_rows = indexed_rows
        self._doc_path_by_id = by_id
        self._doc_path_token_map = token_map
        self._doc_path_prefix_map = prefix_map
        self._doc_path_index_sig = sig

    def _get_doc_path_index(self) -> list[dict[str, Any]]:
        """Klasör yolu/dosya adı eşleştirmesi için hafif bellek içi belge dizinini (imza tabanlı yenilemeli) döner."""
        with self._doc_path_index_lock:
            self._ensure_doc_path_index_locked()
            return self._doc_path_index_rows

    def _get_doc_path_candidates(self, core_tokens: Sequence[str]) -> list[dict[str, Any]]:
        """Yol/dosya adı ters indeksinden yalnızca sorgu terimleriyle kesişen aday belgeleri döner."""
        with self._doc_path_index_lock:
            self._ensure_doc_path_index_locked()
            cand_ids: set[int] = set()
            has_composite = False
            for tok in core_tokens:
                if "-" in tok or "_" in tok:
                    has_composite = True
                    for part in re.split(r"[-_]+", tok):
                        if part:
                            cand_ids.update(self._doc_path_token_map.get(part, ()))
                            if len(part) >= 5:
                                cand_ids.update(self._doc_path_prefix_map.get(part[:5], ()))
                else:
                    cand_ids.update(self._doc_path_token_map.get(tok, ()))
                    if len(tok) >= 5:
                        cand_ids.update(self._doc_path_prefix_map.get(tok[:5], ()))
            if not cand_ids and has_composite:
                return list(self._doc_path_index_rows)
            return [self._doc_path_by_id[did] for did in cand_ids if did in self._doc_path_by_id]

    def find_document_by_name_or_path(self, file_name_or_path: str) -> Optional[dict[str, Any]]:
        """Dosya adı veya yoluna göre tekil belgeyi tüm katalogu okumadan hızlıca bulur."""
        target_norm = normalize_turkish((file_name_or_path or "").strip().lower())
        if not target_norm:
            return None
        entries = self._get_doc_path_index()
        matched_id: Optional[int] = None
        for d in entries:
            if target_norm in d["fn_norm"]:
                matched_id = int(d["id"])
                break
        if matched_id is None:
            for d in entries:
                if target_norm in d["fp_norm"]:
                    matched_id = int(d["id"])
                    break
        if matched_id is None:
            return None
        return self.get_document_by_id(matched_id)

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
        soft_domain_stems = (
            "rapor", "zemin", "etut", "etud", "temel", "proje", "hesap",
            "parsel", "belediye", "oneri", "iyilestir", "belge", "dosya",
            "tablo", "kayit", "liste", "bilgi", "incele", "analiz", "muhend",
        )
        # Tireli/alt çizgili kodları (örn. IZM-2024-101, Beykoz_1459-50_Iksa_Kuyu_REV1) hem bütün hem parça olarak yakala
        raw_tokens = re.findall(r"[a-zA-Z0-9çğıöşüÇĞİÖŞÜ]+(?:[-_][a-zA-Z0-9çğıöşüÇĞİÖŞÜ]+)*", query)
        if not raw_tokens:
            return []

        fts_terms: list[str] = []
        and_groups: list[str] = []
        distinctive_and_groups: list[str] = []
        non_digit_norms: list[str] = []
        path_tokens: list[str] = []
        for t in raw_tokens:
            norm_t = normalize_turkish(t)
            if len(norm_t) < 2 or norm_t in stopwords:
                continue
            if "-" in t or "_" in t:
                variants = [f'"{t}"']
                if norm_t != t.lower():
                    variants.append(f'"{norm_t}"')
                sub_parts = [p for p in re.split(r"[-_]+", t) if p]
                sub_or: list[str] = list(variants)
                for sp in sub_parts:
                    nsp = normalize_turkish(sp)
                    if len(nsp) < 2 or nsp in stopwords:
                        continue
                    path_tokens.append(nsp)
                    if nsp.isdigit():
                        if len(nsp) >= 3:
                            sub_or.append(f'"{nsp}"')
                            fts_terms.append(f'"{nsp}"')
                    else:
                        sub_or.append(f'"{sp}"*')
                        if nsp != sp.lower():
                            sub_or.append(f'"{nsp}"*')
                        fts_terms.append(f'"{sp}"*')
                fts_terms.extend(variants)
                grp_expr = f"({' OR '.join(dict.fromkeys(sub_or))})"
                and_groups.append(grp_expr)
                distinctive_and_groups.append(grp_expr)
                non_digit_norms.append(norm_t)
                path_tokens.append(norm_t)
            elif norm_t.isdigit():
                if len(norm_t) >= 3:
                    fts_terms.append(f'"{norm_t}"')
                    and_groups.append(f'"{norm_t}"')
                    distinctive_and_groups.append(f'"{norm_t}"')
                    path_tokens.append(norm_t)
                elif len(norm_t) >= 2:
                    path_tokens.append(norm_t)
            else:
                non_digit_norms.append(norm_t)
                path_tokens.append(norm_t)
                variants = [f'"{t}"*']
                if norm_t != t.lower():
                    variants.append(f'"{norm_t}"*')
                fts_terms.extend(variants)
                grp_expr = f"({' OR '.join(variants)})"
                and_groups.append(grp_expr)
                if norm_t != "ada" and not any(norm_t.startswith(st) for st in soft_domain_stems):
                    distinctive_and_groups.append(grp_expr)

        if not fts_terms and not path_tokens:
            return []

        cur = self._conn.cursor()
        candidate_rows: list[tuple[sqlite3.Row, float]] = []
        seen_chunk_ids: set[int] = set()
        ver_sql = self._searchable_version_sql("d", "c")

        def _fetch_fts(expr: str, limit_n: int, extra_boost: float = 0.0) -> int:
            if not expr or limit_n <= 0:
                return 0
            cte_limit = min(600, max(int(limit_n) * 3, 120))
            try:
                rows = cur.execute(
                    f"""
                    WITH fts_cands AS MATERIALIZED (
                        SELECT rowid AS cid, bm25(chunks_fts) AS raw_bm25
                        FROM chunks_fts
                        WHERE chunks_fts MATCH ?
                        ORDER BY raw_bm25
                        LIMIT ?
                    )
                    SELECT
                        c.id AS chunk_id,
                        c.doc_id,
                        c.version_id,
                        c.chunk_index,
                        c.text,
                        c.normalized_text,
                        c.page_number,
                        c.section_title,
                        c.section_id,
                        d.file_path,
                        d.file_name,
                        fts_cands.raw_bm25
                    FROM fts_cands
                    JOIN chunks c ON fts_cands.cid = c.id
                    JOIN documents d ON c.doc_id = d.id
                    WHERE d.is_indexed = 1 AND d.is_deleted = 0
                      AND {ver_sql}
                    ORDER BY fts_cands.raw_bm25
                    LIMIT ?
                    """,
                    (expr, cte_limit, limit_n),
                ).fetchall()
            except sqlite3.OperationalError:
                return 0
            added = 0
            for r in rows:
                cid = int(r["chunk_id"])
                if cid not in seen_chunk_ids:
                    seen_chunk_ids.add(cid)
                    candidate_rows.append((r, extra_boost))
                    added += 1
            return added

        # 1) Tüm anlamlı terimleri içeren AND eşleşmesi varsa önce onları çek
        and_added = 0
        if len(and_groups) >= 2:
            and_added += _fetch_fts(" AND ".join(and_groups), max(top_k, 15), extra_boost=0.25)

        sufficient_and = len(and_groups) >= 2 and and_added >= top_k

        # 1b) Çekimli/genel alan sözcükleri yüzünden tam AND az döndüyse ayırt edici terimlerle seçici AND çalıştır
        if (
            not sufficient_and
            and and_added < max(top_k, 10)
            and 2 <= len(distinctive_and_groups) < len(and_groups)
        ):
            and_added += _fetch_fts(" AND ".join(distinctive_and_groups), max(top_k, 20), extra_boost=0.18)

        # 2) Genel OR eşleşmesi (ilk AND yeterli sonucu döndürdüğünde ek tarama çalıştırma)
        if fts_terms and not sufficient_and:
            or_limit = top_k * 3 if len(non_digit_norms) >= 2 else top_k
            _fetch_fts(" OR ".join(dict.fromkeys(fts_terms)), or_limit, extra_boost=0.0)

        # 3) Dosya adı veya klasör yolu (file_path) sorgu terimlerini taşıyan indekslenmiş belgelerin temsilci parçalarını da ekle
        # (Örn: PDF dosyası "ZEMİN ETÜDÜ.pdf" gibi genel ad taşısa bile proje kodu klasör adında yer alabilir)
        core_tokens = list(dict.fromkeys(path_tokens or non_digit_norms))
        if core_tokens:
            doc_candidates = self._get_doc_path_candidates(core_tokens)
            matched_doc_ids: list[tuple[float, int]] = []
            req_hits = min(len(core_tokens), 2) if len(core_tokens) >= 2 else 1
            for dr in doc_candidates:
                if not dr["is_indexed"]:
                    continue
                fn_norm = dr["fn_norm"]
                fp_norm = dr["fp_norm"]
                fn_words = dr["fn_words"]
                fp_words = dr["fp_words"]
                fn_hits = sum(
                    1
                    for tok in core_tokens
                    if (tok in fn_words)
                    or (("-" in tok or "_" in tok) and tok in fn_norm)
                    or (len(tok) >= 5 and any(w.startswith(tok[:5]) for w in fn_words))
                )
                fp_hits = sum(
                    1
                    for tok in core_tokens
                    if (tok in fp_words)
                    or (("-" in tok or "_" in tok) and tok in fp_norm)
                    or (len(tok) >= 5 and any(w.startswith(tok[:5]) for w in fp_words))
                )
                best_hits = max(fn_hits, fp_hits)
                if best_hits >= req_hits:
                    # Klasör adı/dosya adı tam eşleşmesine ekstra öncelik ver
                    rank_score = float(fp_hits) + (0.5 if fn_hits >= req_hits else 0.0)
                    matched_doc_ids.append((rank_score, int(dr["id"])))

            matched_doc_ids.sort(key=lambda x: x[0], reverse=True)
            top_matched = matched_doc_ids[: min(top_k, 8)]
            if top_matched:
                score_by_did = {did: fn_hits for fn_hits, did in top_matched}
                did_placeholders = ",".join("?" for _ in top_matched)
                d_chunks_all = cur.execute(
                    f"""
                    SELECT
                        c.id AS chunk_id,
                        c.doc_id,
                        c.version_id,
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
                    WHERE c.doc_id IN ({did_placeholders}) AND c.chunk_index < 30 AND d.is_deleted = 0
                      AND {ver_sql}
                    ORDER BY c.doc_id, c.chunk_index
                    """,
                    tuple(did for _, did in top_matched),
                ).fetchall()
                chunks_by_did: dict[int, list[sqlite3.Row]] = {}
                for r in d_chunks_all:
                    chunks_by_did.setdefault(int(r["doc_id"]), []).append(r)
                for fn_hits, did in top_matched:
                    scored_d: list[tuple[tuple[int, int], sqlite3.Row]] = []
                    for r in chunks_by_did.get(did, ()):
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
                        boost = (0.32 if tok_in_chunk > 0 else 0.22) + 0.08 * score_by_did[did]
                        candidate_rows.append((r, boost))

        if not candidate_rows:
            return []

        scored_hits: list[tuple[float, SearchHit]] = []
        for idx, (row, extra_boost) in enumerate(candidate_rows):
            fn_norm = normalize_turkish(str(row["file_name"] or "").lower())
            fp_norm = normalize_turkish(str(row["file_path"] or "").lower())
            body_norm = str(row["normalized_text"] or "")
            row_norm = f"{body_norm} {fn_norm} {fp_norm}"
            row_words = set(re.findall(r"[a-z0-9]+", row_norm))

            matched_count = 0
            for tok in core_tokens:
                if (
                    (tok in row_words)
                    or (("-" in tok or "_" in tok) and tok in row_norm)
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
                    version_id=int(row["version_id"]) if row["version_id"] is not None else None,
                ),
            ))

        scored_hits.sort(key=lambda x: x[0], reverse=True)
        return [hit for _, hit in scored_hits[:top_k]]

    def find_documents_by_query(self, query: str, limit: int = 40) -> list[dict[str, Any]]:
        """Klasör yolu (file_path), dosya adı ve FTS5 eşleşmesine göre hafif belge keşfi yapar."""
        clean_q = normalize_turkish((query or "").strip().lower())
        if not clean_q:
            return []
        stopwords = {
            "nedir", "kimdir", "bana", "bize", "bilgisi", "bilgileri", "ver", "listele",
            "goster", "bul", "getir", "anlat", "ozetle", "acikla", "hakkinda", "ilgili",
            "hangi", "nasil", "icin", "ile", "ve", "veya", "bu", "bir", "mi", "mu", "midir",
            "dosya", "dosyalar", "belge", "belgeler", "rapor", "raporu", "raporlari",
        }
        raw_parts = re.findall(r"[a-z0-9]+", clean_q)
        tokens = list(dict.fromkeys(t for t in raw_parts if len(t) >= 2 and t not in stopwords))
        if not tokens:
            tokens = list(dict.fromkeys(t for t in raw_parts if len(t) >= 2))
        if not tokens:
            return []

        rows = self._get_doc_path_index()

        fts_doc_hits: dict[int, float] = {}
        try:
            fts_terms = [t for t in tokens if (not t.isdigit() or len(t) >= 3)]
            if fts_terms:
                fts_doc_hits = self.search_fts5_doc_ids([" ".join(fts_terms[:8])], limit=max(limit * 3, 80))
        except Exception:
            fts_doc_hits = {}

        scored: list[tuple[float, dict[str, Any]]] = []
        compact_q = re.sub(r"\s+", "", clean_q)
        for r in rows:
            did = int(r["id"])
            fn = r["file_name"]
            fp = r["file_path"]
            fn_norm = r["fn_norm"]
            fp_norm = r["fp_norm"]
            fp_words = r["fp_words"]
            fn_words = r["fn_words"]

            exact_phrase_hit = (
                (len(clean_q) >= 4 and (clean_q in fp_norm or clean_q in fn_norm))
                or (len(compact_q) >= 5 and compact_q in r["fp_compact"])
            )
            tok_hits = 0
            fn_tok_hits = 0
            for tok in tokens:
                in_fp = (tok in fp_words) or (len(tok) >= 5 and any(w.startswith(tok[:5]) for w in fp_words))
                in_fn = (tok in fn_words) or (len(tok) >= 5 and any(w.startswith(tok[:5]) for w in fn_words))
                if in_fp:
                    tok_hits += 1
                if in_fn:
                    fn_tok_hits += 1

            fts_score = float(fts_doc_hits.get(did, 0.0) or 0.0)
            if not exact_phrase_hit and tok_hits == 0 and fts_score <= 0.0:
                continue

            cov = tok_hits / max(1, len(tokens))
            score = (
                (10.0 if exact_phrase_hit else 0.0)
                + cov * 5.0
                + tok_hits * 0.6
                + fn_tok_hits * 0.4
                + (1.2 if fts_score > 0 else 0.0)
                + (0.3 if r["is_indexed"] else 0.0)
            )
            scored.append((
                round(score, 4),
                {
                    "doc_id": did,
                    "file_name": fn,
                    "file_path": fp,
                    "extension": r["extension"],
                    "category": r["category"],
                    "page_or_sheet_count": r["page_or_sheet_count"],
                    "is_indexed": bool(r["is_indexed"]),
                    "version_id": r["searchable_version_id"],
                    "matched_tokens": tok_hits,
                    "total_tokens": len(tokens),
                    "score": round(score, 4),
                },
            ))

        scored.sort(key=lambda item: (item[0], item[1]["is_indexed"], -item[1]["doc_id"]), reverse=True)
        return [item for _, item in scored[:max(1, min(100, int(limit)))]]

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

    @staticmethod
    def _searchable_version_sql(doc_alias: str = "d", col_prefix: str = "c") -> str:
        """Arama ve kaynak doğrulamada yalnız yayınlanmış/aranabilir sürümü seçer."""
        return (
            f"(({doc_alias}.searchable_version_id IS NOT NULL AND {col_prefix}.version_id = {doc_alias}.searchable_version_id) "
            f"OR ({doc_alias}.searchable_version_id IS NULL "
            f"AND COALESCE({doc_alias}.vector_status, 'unmeasured') != 'activation_pending' "
            f"AND {col_prefix}.version_id IN (SELECT id FROM document_versions WHERE doc_id = {doc_alias}.id AND is_active = 1)))"
        )

    def get_document_by_id(self, doc_id: int) -> Optional[dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return dict(row) if row else None

    def get_sections_by_doc_id(self, doc_id: int, version_id: Optional[int] = None) -> list[dict[str, Any]]:
        if version_id is None:
            searchable = self.get_searchable_document_version(doc_id)
            if not searchable:
                return []
            eff_vid = int(searchable["id"])
        else:
            eff_vid = int(version_id)
        rows = self._conn.execute(
            "SELECT * FROM sections WHERE doc_id = ? AND version_id = ? ORDER BY id",
            (int(doc_id), eff_vid),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_active_document_version(self, doc_id: int) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM document_versions WHERE doc_id = ? AND is_active = 1 ORDER BY version_number DESC LIMIT 1",
            (doc_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_searchable_document_version(self, doc_id: int) -> Optional[dict[str, Any]]:
        """Arama ve kaynaklı doğrulamada kullanılacak yayımlanmış sürümü döner."""
        doc = self.get_document_by_id(doc_id)
        if not doc or int(doc.get("is_deleted") or 0) == 1:
            return None
        svid = doc.get("searchable_version_id")
        if svid is not None:
            row = self._conn.execute(
                "SELECT * FROM document_versions WHERE id = ? AND doc_id = ?",
                (int(svid), int(doc_id)),
            ).fetchone()
            if row:
                return dict(row)
        if str(doc.get("vector_status") or "") == "activation_pending":
            return None
        return self.get_active_document_version(doc_id)

    def get_searchable_document_version_map(self, doc_ids: Sequence[int]) -> dict[int, int]:
        clean_ids = sorted({int(d) for d in doc_ids if d is not None})
        if not clean_ids:
            return {}
        ph = ",".join("?" for _ in clean_ids)
        rows = self._conn.execute(
            f"""
            SELECT d.id AS doc_id,
                   CASE
                       WHEN d.searchable_version_id IS NOT NULL THEN d.searchable_version_id
                       WHEN COALESCE(d.vector_status, 'unmeasured') = 'activation_pending' THEN NULL
                       ELSE (
                           SELECT dv.id FROM document_versions dv
                           WHERE dv.doc_id = d.id AND dv.is_active = 1
                           ORDER BY dv.version_number DESC LIMIT 1
                       )
                   END AS version_id
            FROM documents d
            WHERE d.is_deleted = 0 AND d.id IN ({ph})
            """,
            tuple(clean_ids),
        ).fetchall()
        return {
            int(r["doc_id"]): int(r["version_id"])
            for r in rows
            if r["version_id"] is not None
        }

    def get_qdrant_excluded_doc_versions(self, limit: int = 64) -> list[tuple[int, int]]:
        """Yayımlanmamış veya henüz temizlenmemiş ancak Qdrant'ta aktif kalabilen sürümleri döner."""
        rows = self._conn.execute(
            """
            SELECT DISTINCT dv.doc_id, dv.id AS version_id
            FROM document_versions dv
            JOIN documents d ON d.id = dv.doc_id
            WHERE d.is_deleted = 0
              AND (d.searchable_version_id IS NULL OR dv.id != d.searchable_version_id)
              AND (
                  d.vector_status = 'activation_pending'
                  OR EXISTS (
                      SELECT 1 FROM vector_cleanup_jobs j
                      WHERE j.doc_id = d.id AND j.status IN ('pending', 'failed')
                  )
              )
            ORDER BY dv.id DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        return [(int(r["doc_id"]), int(r["version_id"])) for r in rows]

    def get_chunks_for_section(
        self,
        doc_id: int,
        section_id: str,
        version_id: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        if version_id is None:
            searchable = self.get_searchable_document_version(doc_id)
            if not searchable:
                return []
            eff_vid = int(searchable["id"])
        else:
            eff_vid = int(version_id)
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE doc_id = ? AND section_id = ? AND version_id = ? ORDER BY chunk_index",
            (int(doc_id), str(section_id), eff_vid),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_cells_by_doc_id(
        self,
        doc_id: int,
        sheet_name: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Belgeye ait arama için etkin sürümün hücre kayıtlarını ve koordinatlarını getirir."""
        cur = self._conn.cursor()
        ver_sql = self._searchable_version_sql("d", "cl")
        if sheet_name:
            rows = cur.execute(
                f"""
                SELECT cl.* FROM cells cl
                JOIN documents d ON d.id = cl.doc_id
                WHERE cl.doc_id = ? AND cl.sheet_name = ? AND d.is_deleted = 0 AND {ver_sql}
                ORDER BY cl.row_index, cl.col_index
                """,
                (doc_id, sheet_name),
            ).fetchall()
        else:
            rows = cur.execute(
                f"""
                SELECT cl.* FROM cells cl
                JOIN documents d ON d.id = cl.doc_id
                WHERE cl.doc_id = ? AND d.is_deleted = 0 AND {ver_sql}
                ORDER BY cl.sheet_name, cl.row_index, cl.col_index
                """,
                (doc_id,),
            ).fetchall()
        return [dict(r) for r in rows]


    def _current_index_version_id_fast(self) -> Optional[int]:
        row = self._conn.execute(
            "SELECT id FROM index_versions WHERE is_current = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return int(row["id"]) if row else None

    @staticmethod
    def _row_effective_production_method(r: Any) -> str:
        pm = str(r["production_method"] or "").strip() if "production_method" in r.keys() else ""
        st = str(r["analysis_state"] or "").strip()
        if st in {"model_generated", "legacy_unverified"} and pm in {"", "draft"}:
            return "legacy_unknown"
        return pm or st or "draft"

    def _row_to_section_card(self, r: Any) -> SectionProfileCard:
        keys = set(r.keys())
        return SectionProfileCard(
            id=int(r["id"]),
            analysis_state=r["analysis_state"],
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
            production_method=self._row_effective_production_method(r),
            model_name=str(r["model_name"]) if ("model_name" in keys and r["model_name"]) else None,
            model_digest=str(r["model_digest"]) if ("model_digest" in keys and r["model_digest"]) else None,
            prompt_version=str(r["prompt_version"]) if ("prompt_version" in keys and r["prompt_version"]) else None,
            schema_version=str(r["schema_version"]) if ("schema_version" in keys and r["schema_version"]) else None,
            deep_think_enabled=bool(r["deep_think_enabled"]) if "deep_think_enabled" in keys else False,
            failure_reason=str(r["failure_reason"]) if ("failure_reason" in keys and r["failure_reason"]) else None,
        )

    def _row_to_document_card(self, r: Any) -> DocumentProfileCard:
        keys = set(r.keys())
        return DocumentProfileCard(
            id=int(r["id"]),
            analysis_state=r["analysis_state"],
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
            production_method=self._row_effective_production_method(r),
            model_name=str(r["model_name"]) if ("model_name" in keys and r["model_name"]) else None,
            model_digest=str(r["model_digest"]) if ("model_digest" in keys and r["model_digest"]) else None,
            prompt_version=str(r["prompt_version"]) if ("prompt_version" in keys and r["prompt_version"]) else None,
            schema_version=str(r["schema_version"]) if ("schema_version" in keys and r["schema_version"]) else None,
            deep_think_enabled=bool(r["deep_think_enabled"]) if "deep_think_enabled" in keys else False,
            failure_reason=str(r["failure_reason"]) if ("failure_reason" in keys and r["failure_reason"]) else None,
        )

    @staticmethod
    def _profile_priority_key(row: Any, cur_idx_id: Optional[int]) -> tuple[int, int, int]:
        st = str(row["analysis_state"] or "")
        is_ready = st in {"model_generated", "partial", "empty_verified"}
        idx_id = int(row["index_version_id"] or 0)
        is_cur = (cur_idx_id is not None and idx_id == cur_idx_id)
        if is_cur and is_ready:
            tier = 0
        elif is_ready:
            tier = 1
        elif is_cur:
            tier = 2
        else:
            tier = 3
        return (tier, -idx_id, -int(row["id"] or 0))

    def _dedupe_preferred_profile_rows(
        self,
        rows: Sequence[Any],
        partition_keys: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        cur_idx_id = self._current_index_version_id_fast()
        winners: dict[tuple[Any, ...], tuple[tuple[int, int, int], dict[str, Any]]] = {}
        for r in rows:
            d = self._row_dict(r)
            pkey = tuple(d.get(k) for k in partition_keys)
            score = self._profile_priority_key(d, cur_idx_id)
            prev = winners.get(pkey)
            if prev is None or score < prev[0]:
                winners[pkey] = (score, d)
        out = [item[1] for item in winners.values()]
        out.sort(key=lambda item: int(item["id"]))
        return out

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
                    analysis_state, production_method, model_name, model_digest,
                    prompt_version, schema_version, deep_think_enabled, failure_reason,
                    embedding_json, embedding_model, embedding_dim, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    card.analysis_state,
                    card.production_method,
                    card.model_name,
                    card.model_digest,
                    card.prompt_version,
                    card.schema_version,
                    int(bool(card.deep_think_enabled)),
                    card.failure_reason,
                    emb_json,
                    emb_mdl,
                    emb_dim,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            return int(cur.lastrowid or 0)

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
                    analysis_state, production_method, model_name, model_digest,
                    prompt_version, schema_version, deep_think_enabled, failure_reason,
                    embedding_json, embedding_model, embedding_dim, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    card.analysis_state,
                    card.production_method,
                    card.model_name,
                    card.model_digest,
                    card.prompt_version,
                    card.schema_version,
                    int(bool(card.deep_think_enabled)),
                    card.failure_reason,
                    emb_json,
                    emb_mdl,
                    emb_dim,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            return int(cur.lastrowid or 0)

    def get_document_profile(
        self,
        doc_id: int,
        version_id: Optional[int] = None,
    ) -> Optional[DocumentProfileCard]:
        """Belgenin istenen (veya yayımlanmış/aranabilir) sürümüne ait en güncel geçerli Seviye 1 Belge Anlam Kartını döner."""
        if version_id is None:
            searchable = self.get_searchable_document_version(doc_id)
            if not searchable:
                return None
            eff_vid = int(searchable["id"])
        else:
            eff_vid = int(version_id)
        cur_idx_id = int(self._current_index_version_id_fast() or -1)
        r = self._conn.execute(
            """
            SELECT * FROM document_profiles
            WHERE doc_id = ? AND version_id = ?
            ORDER BY
                CASE
                    WHEN index_version_id = ? AND analysis_state IN ('model_generated', 'partial', 'empty_verified') THEN 0
                    WHEN analysis_state IN ('model_generated', 'partial', 'empty_verified') THEN 1
                    WHEN index_version_id = ? THEN 2
                    ELSE 3
                END,
                index_version_id DESC,
                id DESC
            LIMIT 1
            """,
            (int(doc_id), eff_vid, cur_idx_id, cur_idx_id),
        ).fetchone()
        if not r:
            return None
        return self._row_to_document_card(r)

    def get_all_document_profiles(self) -> list[DocumentProfileCard]:
        """Tüm kayıtlı Seviye 1 Belge Anlam Kartlarını çeker (yalnız yayımlanmış/aranabilir sürümler; sürüm geçişinde son geçerli kart korunur)."""
        cur = self._conn.cursor()
        ver_sql = self._searchable_version_sql("d", "p")
        rows = cur.execute(
            f"""
            SELECT p.* FROM document_profiles p
            JOIN documents d ON d.id = p.doc_id
            WHERE d.is_deleted = 0 AND {ver_sql}
            ORDER BY p.id
            """
        ).fetchall()
        deduped = self._dedupe_preferred_profile_rows(rows, ("doc_id", "version_id"))
        return [self._row_to_document_card(r) for r in deduped]

    def get_all_section_profiles(self) -> list[SectionProfileCard]:
        """Tüm kayıtlı Seviye 2 Bölüm Anlam Kartlarını çeker (yalnız yayımlanmış/aranabilir sürümler; sürüm geçişinde son geçerli kart korunur)."""
        cur = self._conn.cursor()
        ver_sql = self._searchable_version_sql("d", "p")
        rows = cur.execute(
            f"""
            SELECT p.* FROM section_profiles p
            JOIN documents d ON d.id = p.doc_id
            WHERE d.is_deleted = 0 AND {ver_sql}
            ORDER BY p.id
            """
        ).fetchall()
        deduped = self._dedupe_preferred_profile_rows(rows, ("doc_id", "version_id", "section_db_id"))
        return [self._row_to_section_card(r) for r in deduped]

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

    @staticmethod
    def _sql_normalize_turkish(expr: str) -> str:
        """normalize_turkish() ile birebir uyumlu SQLite Türkçe katlama ifadesi üretir."""
        out = f"({expr})"
        for src, dst in zip("çğıöşüÇĞİÖŞÜâîûÂÎÛI", "cgiosucgiosuaiuaiui"):
            out = f"replace({out}, '{src}', '{dst}')"
        out = f"replace({out}, char(775), '')"
        return f"lower({out})"

    def _ensure_cells_search_index(self) -> None:
        """Hücreler için Türkçe-normalizasyonlu FTS5 arama indeksini (cells_fts) ve eski katalog geçişini kurar."""
        val_expr = lambda p: self._sql_normalize_turkish(
            f"coalesce({p}.raw_value, '') || ' ' || coalesce({p}.cached_value, '')"
        )
        hdr_expr = lambda p: self._sql_normalize_turkish(f"coalesce({p}.column_header, '')")
        with self.atomic("ensure_cells_search_index"):
            existed = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cells_fts'"
            ).fetchone()
            self._conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS cells_fts USING fts5(norm_value, norm_header)"
            )
            if not existed:
                self._conn.execute(
                    f"""
                    INSERT INTO cells_fts(rowid, norm_value, norm_header)
                    SELECT cl.id, {val_expr('cl')}, {hdr_expr('cl')}
                    FROM cells cl
                    """
                )
            else:
                missing_any = self._conn.execute(
                    """
                    SELECT 1 FROM cells cl
                    WHERE NOT EXISTS (SELECT 1 FROM cells_fts f WHERE f.rowid = cl.id)
                    LIMIT 1
                    """
                ).fetchone()
                if missing_any:
                    self._conn.execute(
                        f"""
                        INSERT INTO cells_fts(rowid, norm_value, norm_header)
                        SELECT cl.id, {val_expr('cl')}, {hdr_expr('cl')}
                        FROM cells cl
                        WHERE NOT EXISTS (SELECT 1 FROM cells_fts f WHERE f.rowid = cl.id)
                        """
                    )
            self._conn.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS cells_fts_ai AFTER INSERT ON cells
                BEGIN
                    INSERT INTO cells_fts(rowid, norm_value, norm_header)
                    VALUES (new.id, {val_expr('new')}, {hdr_expr('new')});
                END
                """
            )
            self._conn.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS cells_fts_au AFTER UPDATE ON cells
                BEGIN
                    DELETE FROM cells_fts WHERE rowid = old.id;
                    INSERT INTO cells_fts(rowid, norm_value, norm_header)
                    VALUES (new.id, {val_expr('new')}, {hdr_expr('new')});
                END
                """
            )
            self._conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS cells_fts_ad AFTER DELETE ON cells
                BEGIN
                    DELETE FROM cells_fts WHERE rowid = old.id;
                END
                """
            )

    def get_profile_candidates(self, level: int, query: str, vector_ids=(), limit: int = 100, small_fallback: bool = False):
        table = {1: "document_profiles", 2: "section_profiles"}[level]
        fts = table + "_fts"
        limit = max(1, min(int(limit), 400))
        terms = re.findall(r"[a-z0-9]+", normalize_turkish(query))[:32]
        ids = list(dict.fromkeys(int(i) for i in vector_ids))[:limit]
        ver_sql = self._searchable_version_sql("d", "p")
        part_keys = ("doc_id", "version_id") if level == 1 else ("doc_id", "version_id", "section_db_id")
        if terms:
            match = " OR ".join('"' + term + '"*' for term in terms)
            rows = self._conn.execute(f"""
                SELECT p.id FROM {fts} JOIN {table} p ON p.id={fts}.rowid
                JOIN document_versions v ON v.id=p.version_id JOIN documents d ON d.id=p.doc_id
                WHERE {fts} MATCH ? AND {ver_sql} AND d.is_deleted=0
                ORDER BY {fts}.rank LIMIT ?
            """, (match, limit)).fetchall()
            ids = list(dict.fromkeys(ids + [int(r[0]) for r in rows]))
        base = f"SELECT p.*,d.file_path,d.file_name,d.confidentiality FROM {table} p JOIN document_versions v ON v.id=p.version_id JOIN documents d ON d.id=p.doc_id WHERE {ver_sql} AND d.is_deleted=0"
        if small_fallback:
            # Compatibility for small/offline pilots; never load a large archive.
            rows = self._conn.execute(base + " ORDER BY p.id LIMIT 513").fetchall()
            if len(rows) <= 512:
                return self._dedupe_preferred_profile_rows(rows, part_keys)
        if not ids:
            return []
        rows = self._conn.execute(base + " AND p.id IN (" + ','.join('?' for _ in ids) + ")", ids).fetchall()
        if not rows:
            return []
        # Ensure we never surface a draft card from a newer index_version when a valid prior card exists for the same (doc_id, version_id[, section_db_id]).
        doc_ids = sorted({int(r["doc_id"]) for r in rows})
        all_for_docs = self._conn.execute(
            base + " AND p.doc_id IN (" + ",".join("?" for _ in doc_ids) + ")",
            doc_ids,
        ).fetchall()
        preferred = self._dedupe_preferred_profile_rows(all_for_docs, part_keys)
        matched_parts = {tuple(r[k] for k in part_keys) for r in rows}
        return [r for r in preferred if tuple(r.get(k) for k in part_keys) in matched_parts]

    def get_active_document_profile_rows(self) -> list[dict[str, Any]]:
        """Aktif belge anlam kartlarını ham satır ve embedding_json bilgisiyle çeker."""
        rows = self._conn.execute(
            """
            SELECT p.*, d.file_path, d.file_name, d.confidentiality
            FROM document_profiles p
            JOIN document_versions v ON v.id = p.version_id
            JOIN documents d ON d.id = p.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0
            ORDER BY p.id
            """
        ).fetchall()
        return self._dedupe_preferred_profile_rows(rows, ("doc_id", "version_id"))

    def get_active_section_profile_rows(self) -> list[dict[str, Any]]:
        """Aktif bölüm anlam kartlarını ham satır ve embedding_json bilgisiyle çeker."""
        rows = self._conn.execute(
            """
            SELECT p.*, d.file_path, d.file_name, d.confidentiality
            FROM section_profiles p
            JOIN document_versions v ON v.id = p.version_id
            JOIN documents d ON d.id = p.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0
            ORDER BY p.id
            """
        ).fetchall()
        return self._dedupe_preferred_profile_rows(rows, ("doc_id", "version_id", "section_db_id"))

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
                    ORDER BY p.id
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
                    ORDER BY p.id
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
                    ORDER BY c.id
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
                    index_version_id, run_id, entity_name, event_name, cell_ref,
                    fact_type, fact_key, fact_value, unit,
                    page_number, char_start, char_end,
                    evidence_quote, confidence, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fact.doc_id,
                    fact.version_id,
                    fact.section_db_id,
                    fact.chunk_id,
                    fact.index_version_id,
                    fact.run_id,
                    fact.entity_name,
                    fact.event_name,
                    fact.cell_ref,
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
            return int(cur.lastrowid or 0)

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
            return int(cur.lastrowid or 0)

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

    def _current_index_job_scope_sql(self, alias: str = "j") -> str:
        cur_idx = self._current_index_version_id_fast()
        if cur_idx is None:
            return "1=1"
        return f"{alias}.index_version_id = {int(cur_idx)}"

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
        idx_scope = self._current_index_job_scope_sql("j")
        params.append(limit)
        rows = cur.execute(
            f"""
            SELECT * FROM processing_jobs AS j
            WHERE status IN ('pending', 'failed') AND attempt_count < max_retries
              AND {idx_scope}
              AND version_id IN (SELECT v.id FROM document_versions v JOIN documents d ON d.id=v.doc_id WHERE v.is_active=1 AND d.is_deleted=0)
              AND (job_type != 'document_profile' OR (
                  NOT EXISTS (
                      SELECT 1 FROM processing_jobs child
                      WHERE child.doc_id=j.doc_id AND child.version_id=j.version_id
                        AND child.index_version_id=j.index_version_id
                        AND child.job_type='section_profile'
                        AND NOT (
                            child.status IN ('completed', 'skipped')
                            OR (child.status = 'failed' AND child.attempt_count >= child.max_retries)
                        )
                  )
                  AND (
                      NOT EXISTS (
                          SELECT 1 FROM processing_jobs c0
                          WHERE c0.doc_id=j.doc_id AND c0.version_id=j.version_id
                            AND c0.index_version_id=j.index_version_id
                            AND c0.job_type='section_profile'
                      )
                      OR EXISTS (
                          SELECT 1 FROM processing_jobs c1
                          WHERE c1.doc_id=j.doc_id AND c1.version_id=j.version_id
                            AND c1.index_version_id=j.index_version_id
                            AND c1.job_type='section_profile'
                            AND c1.status IN ('completed', 'skipped')
                      )
                  )
              ))
              {type_clause}
            ORDER BY doc_id, CASE job_type WHEN 'section_profile' THEN 0 ELSE 1 END, id
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_job_counts(self, active_only: bool = False) -> dict[str, int]:
        cur = self._conn.cursor()
        idx_scope = self._current_index_job_scope_sql("processing_jobs")
        if active_only:
            scope = (
                f"WHERE {idx_scope} AND version_id IN "
                "(SELECT v.id FROM document_versions v JOIN documents d ON d.id=v.doc_id WHERE v.is_active=1 AND d.is_deleted=0)"
            )
        else:
            scope = f"WHERE {idx_scope}"
        rows = cur.execute(
            f"SELECT status, COUNT(*) AS cnt FROM processing_jobs {scope} GROUP BY status"
        ).fetchall()
        counts = {"pending": 0, "running": 0, "completed": 0, "failed": 0, "skipped": 0}
        for r in rows:
            counts[r["status"]] = int(r["cnt"])
        return counts

    def get_job_counts_by_type(self, active_only: bool = True) -> dict[str, dict[str, int]]:
        cur = self._conn.cursor()
        idx_scope = self._current_index_job_scope_sql("processing_jobs")
        if active_only:
            scope = (
                f"WHERE {idx_scope} AND version_id IN "
                "(SELECT v.id FROM document_versions v JOIN documents d ON d.id=v.doc_id WHERE v.is_active=1 AND d.is_deleted=0)"
            )
        else:
            scope = f"WHERE {idx_scope}"
        rows = cur.execute(
            f"SELECT job_type, status, COUNT(*) AS cnt FROM processing_jobs {scope} GROUP BY job_type, status"
        ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            jt = str(r["job_type"])
            bucket = out.setdefault(jt, {"pending": 0, "running": 0, "completed": 0, "failed": 0, "skipped": 0})
            bucket[str(r["status"])] = int(r["cnt"])
        return out

    def get_deep_analysis_document_queue(
        self,
        limit: int = 120,
        status_filter: Optional[str] = None,
    ) -> dict[str, Any]:
        """Aktif arşiv belgelerinin derin analiz sırasını ve belge bazlı ilerlemesini döndürür."""
        cur = self._conn.cursor()
        idx_scope = self._current_index_job_scope_sql("j")
        rows = cur.execute(
            f"""
            SELECT
                d.id AS doc_id,
                d.file_name,
                d.file_path,
                d.category,
                COUNT(*) AS total_jobs,
                SUM(CASE WHEN j.status = 'completed' THEN 1 ELSE 0 END) AS completed_jobs,
                SUM(CASE WHEN j.status = 'pending' THEN 1 ELSE 0 END) AS pending_jobs,
                SUM(CASE WHEN j.status = 'running' THEN 1 ELSE 0 END) AS running_jobs,
                SUM(CASE WHEN j.status = 'failed' THEN 1 ELSE 0 END) AS failed_jobs,
                SUM(CASE WHEN j.status = 'skipped' THEN 1 ELSE 0 END) AS skipped_jobs,
                SUM(CASE WHEN j.job_type = 'section_profile' THEN 1 ELSE 0 END) AS total_sections,
                SUM(CASE WHEN j.job_type = 'section_profile' AND j.status = 'completed' THEN 1 ELSE 0 END) AS completed_sections,
                MAX(CASE WHEN j.job_type = 'document_profile' THEN j.status END) AS doc_profile_status,
                MAX(CASE WHEN j.status = 'running' THEN j.id ELSE 0 END) AS running_job_id,
                MAX(CASE WHEN j.status = 'failed' THEN j.error_message END) AS last_error,
                MAX(COALESCE(j.completed_at, j.started_at)) AS last_activity_at
            FROM processing_jobs j
            JOIN document_versions v ON v.id = j.version_id
            JOIN documents d ON d.id = j.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0 AND {idx_scope}
            GROUP BY d.id, d.file_name, d.file_path, d.category
            ORDER BY d.id
            """
        ).fetchall()

        active_sections: dict[int, str] = {}
        for sr in cur.execute(
            f"""
            SELECT j.doc_id, j.job_type, s.title AS section_title
            FROM processing_jobs j
            LEFT JOIN sections s ON s.id = j.section_db_id
            WHERE j.status = 'running' AND {idx_scope}
            ORDER BY j.id DESC
            """
        ).fetchall():
            did = int(sr["doc_id"])
            if did not in active_sections:
                if sr["job_type"] == "document_profile":
                    active_sections[did] = "Belge anlam kartı sentezleniyor"
                elif sr["section_title"]:
                    active_sections[did] = str(sr["section_title"])

        summary = {
            "total_docs": len(rows),
            "completed_docs": 0,
            "in_progress_docs": 0,
            "pending_docs": 0,
            "failed_docs": 0,
        }
        items: list[dict[str, Any]] = []
        for idx, r in enumerate(rows, 1):
            total_jobs = int(r["total_jobs"] or 0)
            completed_jobs = int(r["completed_jobs"] or 0)
            pending_jobs = int(r["pending_jobs"] or 0)
            running_jobs = int(r["running_jobs"] or 0)
            failed_jobs = int(r["failed_jobs"] or 0)
            skipped_jobs = int(r["skipped_jobs"] or 0)
            done_equiv = completed_jobs + skipped_jobs
            pct = round((done_equiv / total_jobs) * 100.0, 1) if total_jobs > 0 else 0.0
            doc_prof_st = str(r["doc_profile_status"] or "pending")

            if running_jobs > 0:
                doc_status = "running"
                summary["in_progress_docs"] += 1
            elif pending_jobs == 0 and failed_jobs == 0 and total_jobs > 0:
                doc_status = "completed"
                summary["completed_docs"] += 1
            elif pending_jobs == 0 and failed_jobs > 0:
                doc_status = "failed"
                summary["failed_docs"] += 1
            elif completed_jobs > 0 or failed_jobs > 0:
                doc_status = "in_progress"
                summary["in_progress_docs"] += 1
                if failed_jobs > 0:
                    summary["failed_docs"] += 1
            else:
                doc_status = "pending"
                summary["pending_docs"] += 1

            if doc_status == "running":
                stage = "document_profile" if doc_prof_st == "running" else "section_profile"
            elif doc_status == "completed":
                stage = "completed"
            elif doc_status == "failed":
                stage = "failed"
            elif pending_jobs > 0 and completed_jobs > 0:
                stage = "document_profile" if (int(r["total_sections"] or 0) <= int(r["completed_sections"] or 0) and doc_prof_st == "pending") else "section_profile"
            else:
                stage = "queued"

            if status_filter and status_filter != "all":
                if status_filter == "active" and doc_status not in {"running", "in_progress", "pending"}:
                    continue
                elif status_filter == "completed" and doc_status != "completed":
                    continue
                elif status_filter == "failed" and failed_jobs == 0:
                    continue
                elif status_filter == "running" and doc_status not in {"running", "in_progress"}:
                    continue

            items.append({
                "order_index": idx,
                "doc_id": int(r["doc_id"]),
                "file_name": str(r["file_name"]),
                "category": str(r["category"]),
                "total_jobs": total_jobs,
                "completed_jobs": completed_jobs,
                "pending_jobs": pending_jobs,
                "running_jobs": running_jobs,
                "failed_jobs": failed_jobs,
                "skipped_jobs": skipped_jobs,
                "total_sections": int(r["total_sections"] or 0),
                "completed_sections": int(r["completed_sections"] or 0),
                "progress_percent": pct,
                "doc_profile_status": doc_prof_st,
                "doc_status": doc_status,
                "current_stage": stage,
                "active_section_title": active_sections.get(int(r["doc_id"])),
                "last_error": r["last_error"],
                "last_activity_at": r["last_activity_at"],
            })

        # Sort so active/running docs appear clearly in sequence, preserving natural order
        if limit and limit > 0:
            items = items[:limit]
        return {"summary": summary, "documents": items}

    def get_deep_analysis_coverage(self) -> dict[str, Any]:
        """Kaynak kapsama, üretim yöntemi dağılımı ve kanıtlı olgu metriklerini salt-okunur döndürür."""
        cur = self._conn.cursor()
        doc_health = {
            str(r["health_status"]): int(r["cnt"])
            for r in cur.execute(
                "SELECT COALESCE(health_status, 'unknown') AS health_status, COUNT(*) AS cnt FROM documents WHERE is_deleted = 0 GROUP BY health_status"
            ).fetchall()
        }
        cur_idx = self._current_index_version_id_fast()
        sec_rows = cur.execute(
            """
            SELECT p.doc_id, p.version_id, p.index_version_id, p.section_db_id, p.id,
                   p.analysis_state, p.production_method
            FROM section_profiles p
            JOIN document_versions v ON v.id = p.version_id
            JOIN documents d ON d.id = p.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0
            ORDER BY p.id
            """
        ).fetchall()
        sec_active = (
            [dict(r) for r in sec_rows if int(r["index_version_id"]) == cur_idx]
            if cur_idx is not None and any(int(r["index_version_id"]) == cur_idx for r in sec_rows)
            else self._dedupe_preferred_profile_rows(sec_rows, ("doc_id", "version_id", "section_db_id"))
        )
        doc_rows = cur.execute(
            """
            SELECT p.doc_id, p.version_id, p.index_version_id, p.id,
                   p.analysis_state, p.production_method
            FROM document_profiles p
            JOIN document_versions v ON v.id = p.version_id
            JOIN documents d ON d.id = p.doc_id
            WHERE v.is_active = 1 AND d.is_deleted = 0
            ORDER BY p.id
            """
        ).fetchall()
        doc_active = (
            [dict(r) for r in doc_rows if int(r["index_version_id"]) == cur_idx]
            if cur_idx is not None and any(int(r["index_version_id"]) == cur_idx for r in doc_rows)
            else self._dedupe_preferred_profile_rows(doc_rows, ("doc_id", "version_id"))
        )

        sec_states: dict[str, int] = {}
        prod_methods: dict[str, int] = {}
        for r in sec_active:
            st = str(r.get("analysis_state") or "draft")
            sec_states[st] = sec_states.get(st, 0) + 1
            pm = self._row_effective_production_method(r)
            prod_methods[pm] = prod_methods.get(pm, 0) + 1
        doc_states: dict[str, int] = {}
        for r in doc_active:
            st = str(r.get("analysis_state") or "draft")
            doc_states[st] = doc_states.get(st, 0) + 1

        ev_accepted = 0
        ev_rejected = 0
        try:
            for er in cur.execute("SELECT accepted, COUNT(*) AS cnt FROM analysis_evidence GROUP BY accepted").fetchall():
                if int(er["accepted"] or 0) == 1:
                    ev_accepted = int(er["cnt"])
                else:
                    ev_rejected = int(er["cnt"])
        except Exception:
            pass

        empty_verified = int(sec_states.get("empty_verified", 0))
        llm_sections = int(prod_methods.get("llm_single", 0)) + int(prod_methods.get("llm_grouped", 0))
        partial_sections = int(sec_states.get("partial", 0))
        failed_sections = int(sec_states.get("failed", 0))
        ocr_pending_docs = int(doc_health.get("ocr_required", 0)) + int(doc_health.get("needs_ocr", 0))
        unreadable_docs = int(doc_health.get("corrupt", 0)) + int(doc_health.get("failed", 0)) + int(doc_health.get("unsupported", 0))
        true_empty_docs = int(doc_health.get("empty", 0))
        healthy_docs = int(doc_health.get("healthy", 0))
        total_docs = sum(doc_health.values())
        extraction_gaps = ocr_pending_docs + unreadable_docs

        return {
            "current_index_version_id": cur_idx,
            "total_documents": total_docs,
            "documents_by_health": doc_health,
            "healthy_documents": healthy_docs,
            "empty_documents": true_empty_docs,
            "ocr_pending_documents": ocr_pending_docs,
            "unreadable_or_failed_documents": unreadable_docs,
            "total_sections": len(sec_active),
            "llm_processed_sections": llm_sections,
            "empty_verified_sections": empty_verified,
            "partial_sections": partial_sections,
            "failed_sections": failed_sections,
            "section_states": sec_states,
            "document_states": doc_states,
            "production_methods": prod_methods,
            "grounded_facts_accepted": ev_accepted,
            "grounded_facts_rejected": ev_rejected,
            "full_coverage_achieved": (
                extraction_gaps == 0
                and failed_sections == 0
                and partial_sections == 0
                and int(sec_states.get("draft", 0)) == 0
                and int(doc_states.get("draft", 0)) == 0
            ),
        }

    def preview_model_transition(
        self,
        target_model: str,
        model_digest: Optional[str] = None,
        prompt_version: str = "phase3-v6",
        schema_version: str = "schema-v2",
        deep_think_enabled: bool = False,
    ) -> dict[str, Any]:
        """Yazma yapmadan yeni model/istem/şema geçişinden etkilenecek kayıt sayısını önizler."""
        cur_idx_id = self._current_index_version_id_fast()
        cur_idx_row = (
            dict(
                self._conn.execute("SELECT * FROM index_versions WHERE id = ?", (cur_idx_id,)).fetchone() or {}
            )
            if cur_idx_id is not None
            else {}
        )
        digest_part = (model_digest or "").strip()
        target_identity = f"{target_model.strip()}@{digest_part}|{prompt_version}|{schema_version}|think={int(bool(deep_think_enabled))}"
        target_tag = "phase3-" + hashlib.sha256(target_identity.encode()).hexdigest()[:24]
        existing_target = self._conn.execute(
            "SELECT id, version_tag FROM index_versions WHERE version_tag = ?",
            (target_tag,),
        ).fetchone()
        target_idx_id = int(existing_target["id"]) if existing_target else None

        active_sec_total = int(
            self._conn.execute(
                """
                SELECT COUNT(DISTINCT s.id)
                FROM sections s
                JOIN document_versions v ON v.id = s.version_id
                JOIN documents d ON d.id = s.doc_id
                WHERE v.is_active = 1 AND d.is_deleted = 0
                """
            ).fetchone()[0]
        )
        active_doc_total = int(
            self._conn.execute(
                """
                SELECT COUNT(DISTINCT d.id)
                FROM documents d
                JOIN document_versions v ON v.doc_id = d.id
                WHERE v.is_active = 1 AND d.is_deleted = 0 AND d.is_indexed = 1
                """
            ).fetchone()[0]
        )
        already_ready_sec = 0
        already_ready_doc = 0
        if target_idx_id is not None:
            already_ready_sec = int(
                self._conn.execute(
                    """
                    SELECT COUNT(*) FROM section_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE p.index_version_id = ? AND v.is_active = 1 AND d.is_deleted = 0
                      AND p.analysis_state IN ('model_generated', 'empty_verified')
                    """,
                    (target_idx_id,),
                ).fetchone()[0]
            )
            already_ready_doc = int(
                self._conn.execute(
                    """
                    SELECT COUNT(*) FROM document_profiles p
                    JOIN document_versions v ON v.id = p.version_id
                    JOIN documents d ON d.id = p.doc_id
                    WHERE p.index_version_id = ? AND v.is_active = 1 AND d.is_deleted = 0
                      AND p.analysis_state IN ('model_generated', 'empty_verified')
                    """,
                    (target_idx_id,),
                ).fetchone()[0]
            )
        cur_valid_docs = int(
            self._conn.execute(
                """
                SELECT COUNT(DISTINCT p.doc_id) FROM document_profiles p
                JOIN document_versions v ON v.id = p.version_id
                JOIN documents d ON d.id = p.doc_id
                WHERE v.is_active = 1 AND d.is_deleted = 0
                  AND p.analysis_state IN ('model_generated', 'partial', 'empty_verified')
                """
            ).fetchone()[0]
        )
        return {
            "write_performed": False,
            "current_index_version_id": cur_idx_id,
            "current_version_tag": cur_idx_row.get("version_tag"),
            "current_llm_model": cur_idx_row.get("llm_model"),
            "target_model": target_model.strip(),
            "target_digest": digest_part or None,
            "target_prompt_version": prompt_version,
            "target_schema_version": schema_version,
            "target_deep_think": bool(deep_think_enabled),
            "target_version_tag": target_tag,
            "target_index_exists": target_idx_id is not None,
            "target_index_version_id": target_idx_id,
            "needs_migration": (cur_idx_row.get("version_tag") != target_tag),
            "affected_sections_count": max(0, active_sec_total - already_ready_sec),
            "affected_documents_count": max(0, active_doc_total - already_ready_doc),
            "total_active_sections": active_sec_total,
            "total_active_documents": active_doc_total,
            "preserved_valid_documents_during_transition": cur_valid_docs,
        }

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
            d = self._row_dict(r)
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
                f"SELECT id, chunk_index, page_number, char_start, char_end, section_id, section_path, text FROM chunks WHERE id IN ({placeholders}) ORDER BY chunk_index",
                tuple(chunk_ids),
            ).fetchall()
            chunks_data = [self._row_dict(r) for r in c_rows]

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
            "SELECT id, chunk_index, page_number, char_start, char_end, section_id, section_path, text FROM chunks WHERE doc_id = ? AND version_id=? ORDER BY chunk_index",
            (doc_id, row["version_id"]),
        ).fetchall()
        chunks_data = [self._row_dict(r) for r in c_rows]
        max_char = max((int(c["char_end"]) for c in chunks_data), default=0)

        return SourceTraceabilityChain(
            level=1,
            card_or_fact_id=int(row["id"]),
            doc_id=doc_id,
            file_path=str(row["file_path"]),
            file_name=str(row["file_name"]),
            sha256=row["sha256"],
            version_number=int(row["version_number"]),
            page_start=min((int(c["page_number"]) for c in chunks_data if c.get("page_number")), default=0),
            page_end=max((int(c["page_number"]) for c in chunks_data if c.get("page_number")), default=0),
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
        self._conn.commit()
        return int(cur.lastrowid or 0)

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
        return int(cur.lastrowid or 0)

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
            ORDER BY dr.id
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
            ORDER BY dr.id
            """,
            (doc_id, doc_id),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_all_relations(self) -> list[dict[str, Any]]:
        """Tüm kayıtlı belge ilişkilerini çeker."""
        cur = self._conn.cursor()
        rows = cur.execute("SELECT * FROM document_relations ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    # =========================================================================
    # Faz 8: Doküman Yönetimi, Artımlı Güncelleme ve Yedekleme/Geri Yükleme
    # =========================================================================

    def get_all_documents(self) -> list[dict[str, Any]]:
        """Katalogdaki tüm belgeleri temel ve vektör etkinleştirme alanlarıyla döndürür."""
        cur = self._conn.cursor()
        rows = cur.execute(
            """
            SELECT d.id, d.file_path, d.file_name, d.extension, d.category, d.size_bytes,
                   d.sha256, d.modified_at, d.health_status, d.confidentiality, d.is_indexed, d.indexed_at,
                   d.source_id, d.searchable_version_id, d.vector_status, d.vector_model, d.vector_dim, d.vector_digest,
                   d.vector_points_expected, d.vector_points_written, d.vector_error,
                   (
                       SELECT dv.id FROM document_versions dv
                       WHERE dv.doc_id = d.id AND dv.is_active = 1
                       ORDER BY dv.version_number DESC LIMIT 1
                   ) AS active_version_id,
                   (
                       SELECT dv.version_number FROM document_versions dv
                       WHERE dv.doc_id = d.id AND dv.is_active = 1
                       ORDER BY dv.version_number DESC LIMIT 1
                   ) AS active_version_number
            FROM documents d
            WHERE d.is_deleted = 0
            ORDER BY d.id
            """
        ).fetchall()
        status_labels = {
            "activation_pending": "Etkinleştirme bekleniyor",
            "synced": "Vektörler hazır",
            "pending": "Vektör yazımı bekleniyor",
            "failed": "Vektör hatası",
            "partial": "Kısmi vektör yazımı",
            "hash_fallback": "Yedek hash vektör",
            "stale": "Profil güncel değil",
            "not_applicable": "Vektör gerekmiyor",
            "unmeasured": "Ölçülmedi",
        }
        out: list[dict[str, Any]] = []
        for r in rows:
            d = self._row_dict(r)
            vstat = str(d.get("vector_status") or "unmeasured")
            d["vector_status_label"] = status_labels.get(vstat, vstat)
            d["activation_pending"] = vstat == "activation_pending"
            d["search_ready"] = bool(
                int(d.get("is_indexed") or 0) == 1
                and (d.get("searchable_version_id") is not None or vstat != "activation_pending")
            )
            out.append(d)
        return out

    def remove_document(self, doc_id: int) -> bool:
        """Hide a removed source from active search without destroying evidence history."""
        with self.atomic():
            cur = self._conn.cursor()
            if not cur.execute("SELECT id FROM documents WHERE id=? AND is_deleted=0", (doc_id,)).fetchone():
                return False
            for row in cur.execute("SELECT id FROM chunks WHERE doc_id=?", (doc_id,)).fetchall():
                cur.execute("DELETE FROM chunks_fts WHERE rowid=?", (row['id'],))
            cur.execute("UPDATE documents SET is_deleted=1,is_indexed=0,searchable_version_id=NULL WHERE id=?", (doc_id,))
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

    @staticmethod
    def _clean_owner_scope(
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
    ) -> tuple[Optional[str], Optional[str]]:
        uid = (owner_user_id or "").strip() or None
        anon = None if uid else ((anon_token_hash or "").strip() or None)
        return uid, anon

    @staticmethod
    def _chat_row_matches_scope(
        row_owner_user_id: Optional[str],
        row_anon_hash: Optional[str],
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        allow_admin_read: bool = False,
        allow_admin_write: bool = False,
        enforce_scope: bool = True,
    ) -> bool:
        if not enforce_scope:
            return True
        if is_admin and (allow_admin_read or allow_admin_write):
            return True
        uid, anon = CatalogModel._clean_owner_scope(owner_user_id, anon_token_hash)
        row_uid = (row_owner_user_id or "").strip() or None
        row_anon = (row_anon_hash or "").strip() or None
        if uid is not None:
            return row_uid == uid
        if anon is not None:
            return row_uid is None and row_anon == anon
        return False

    def check_chat_session_access(
        self,
        session_id: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        allow_admin_read: bool = False,
        allow_admin_write: bool = False,
        enforce_scope: bool = True,
    ) -> str:
        """Returns 'not_found', 'allowed', or 'forbidden'."""
        sid = (session_id or "").strip()
        if not sid:
            return "not_found"
        row = self._conn.execute(
            "SELECT owner_user_id, anon_token_hash FROM chat_sessions WHERE id = ?",
            (sid,),
        ).fetchone()
        if not row:
            return "not_found"
        if self._chat_row_matches_scope(
            row["owner_user_id"],
            row["anon_token_hash"],
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            allow_admin_read=allow_admin_read,
            allow_admin_write=allow_admin_write or is_admin,
            enforce_scope=enforce_scope,
        ):
            return "allowed"
        return "forbidden"

    def create_chat_session(
        self,
        session_id: Optional[str] = None,
        title: Optional[str] = None,
        mode: str = "assistant",
        model_name: Optional[str] = None,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> dict[str, Any]:
        target = self._prepare_write_target()
        if target is not self:
            return target.create_chat_session(
                session_id=session_id,
                title=title,
                mode=mode,
                model_name=model_name,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
        uid, anon = self._clean_owner_scope(owner_user_id, anon_token_hash)
        sid = (session_id or "").strip() or uuid.uuid4().hex
        explicit_sid = bool((session_id or "").strip())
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
        deleted_payload: dict[str, Any] = {
            "id": sid,
            "title": "Silinmiş sohbet",
            "title_source": "deleted",
            "title_locked": True,
            "mode": clean_mode,
            "model_name": model_name,
            "owner_user_id": uid,
            "is_anonymous_owner": uid is None,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "preview": "",
            "deleted": True,
            "ignored_deleted": True,
        }
        try:
            with self.atomic(label="create_chat_session"):
                retarget = self._resolve_active_catalog()
                if retarget is not self:
                    retarget_target = retarget
                else:
                    retarget_target = None
                    if explicit_sid:
                        tomb = self._conn.execute(
                            "SELECT deleted_at FROM deleted_chat_sessions WHERE session_id = ?",
                            (sid,),
                        ).fetchone()
                        if tomb:
                            return deleted_payload
                    existing = self._conn.execute("SELECT * FROM chat_sessions WHERE id = ?", (sid,)).fetchone()
                    if existing:
                        if enforce_scope and not self._chat_row_matches_scope(
                            existing["owner_user_id"],
                            existing["anon_token_hash"],
                            owner_user_id=uid,
                            anon_token_hash=anon,
                            is_admin=is_admin,
                            allow_admin_write=True,
                            enforce_scope=True,
                        ):
                            raise PermissionError("Bu sohbet oturumuna erişim yetkiniz yok.")
                        row_dict = self._row_dict(existing)
                        row_dict.pop("anon_token_hash", None)
                        row_dict["is_anonymous_owner"] = not bool(row_dict.get("owner_user_id"))
                        row_dict.setdefault("message_count", 0)
                        row_dict.setdefault("preview", "")
                        return row_dict
                    self._conn.execute(
                        """
                        INSERT INTO chat_sessions (
                            id, title, title_source, title_locked, mode, model_name,
                            owner_user_id, anon_token_hash, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (sid, clean_title, title_source, title_locked, clean_mode, model_name, uid, anon, now, now),
                    )
        except sqlite3.IntegrityError as exc:
            if "deleted_chat_session_tombstone" in str(exc):
                return deleted_payload
            raise
        if retarget_target is not None:
            return retarget_target.create_chat_session(
                session_id=session_id,
                title=title,
                mode=mode,
                model_name=model_name,
                owner_user_id=uid,
                anon_token_hash=anon,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
        return {
            "id": sid,
            "title": clean_title,
            "title_source": title_source,
            "title_locked": bool(title_locked),
            "mode": clean_mode,
            "model_name": model_name,
            "owner_user_id": uid,
            "is_anonymous_owner": uid is None,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "preview": "",
        }

    def list_chat_sessions(
        self,
        limit: int = 100,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        include_all: bool = False,
        filter_user_id: Optional[str] = None,
        query: Optional[str] = None,
        enforce_scope: bool = False,
    ) -> list[dict[str, Any]]:
        uid, anon = self._clean_owner_scope(owner_user_id, anon_token_hash)
        where_clauses: list[str] = []
        params: list[Any] = []
        if include_all:
            fuid = (filter_user_id or "").strip()
            if fuid == "__anonymous__":
                where_clauses.append("s.owner_user_id IS NULL")
            elif fuid:
                where_clauses.append("s.owner_user_id = ?")
                params.append(fuid)
            q_clean = " ".join((query or "").strip().lower().split())
            if q_clean:
                like = f"%{q_clean}%"
                where_clauses.append(
                    "(LOWER(s.title) LIKE ? OR LOWER(COALESCE(u.email, '')) LIKE ? OR LOWER(COALESCE(u.full_name, '')) LIKE ?)"
                )
                params.extend([like, like, like])
        elif uid is not None:
            where_clauses.append("s.owner_user_id = ?")
            params.append(uid)
        elif anon is not None:
            where_clauses.append("s.owner_user_id IS NULL AND s.anon_token_hash = ?")
            params.append(anon)
        elif enforce_scope:
            return []

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        params.append(max(1, int(limit)))
        rows = self._conn.execute(
            f"""
            SELECT s.id, s.title, s.title_source, s.title_locked, s.mode, s.model_name,
                   s.owner_user_id, s.created_at, s.updated_at,
                   u.email AS owner_email, u.full_name AS owner_full_name, u.role AS owner_role,
                   COUNT(m.id) AS message_count,
                   COALESCE((SELECT content FROM chat_messages lm WHERE lm.session_id = s.id ORDER BY lm.id DESC LIMIT 1), '') AS last_content
            FROM chat_sessions s
            LEFT JOIN chat_messages m ON m.session_id = s.id
            LEFT JOIN users u ON u.id = s.owner_user_id
            {where_sql}
            GROUP BY s.id
            ORDER BY s.updated_at DESC, s.rowid DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            d = self._row_dict(r)
            d["title_locked"] = bool(d.get("title_locked"))
            d["is_anonymous_owner"] = not bool(d.get("owner_user_id"))
            if d["is_anonymous_owner"] and not d.get("owner_full_name"):
                d["owner_full_name"] = "Anonim Oturum"
            preview = " ".join(str(d.pop("last_content", "") or "").split())
            d["preview"] = preview if len(preview) <= 90 else preview[:87].rstrip() + "…"
            items.append(d)
        return items

    def get_chat_session(
        self,
        session_id: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
        include_messages: bool = True,
    ) -> Optional[dict[str, Any]]:
        sid = (session_id or "").strip()
        if not sid:
            return None
        row = self._conn.execute(
            """
            SELECT s.*, u.email AS owner_email, u.full_name AS owner_full_name, u.role AS owner_role
            FROM chat_sessions s
            LEFT JOIN users u ON u.id = s.owner_user_id
            WHERE s.id = ?
            """,
            (sid,),
        ).fetchone()
        if not row:
            return None
        if enforce_scope and not self._chat_row_matches_scope(
            row["owner_user_id"],
            row["anon_token_hash"],
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            allow_admin_read=True,
            allow_admin_write=True,
            enforce_scope=True,
        ):
            raise PermissionError("Bu sohbet oturumuna erişim yetkiniz yok.")
        session = self._row_dict(row)
        session.pop("anon_token_hash", None)
        session["title_locked"] = bool(session.get("title_locked"))
        session.setdefault("title_source", "provisional")
        session["is_anonymous_owner"] = not bool(session.get("owner_user_id"))
        if session["is_anonymous_owner"] and not session.get("owner_full_name"):
            session["owner_full_name"] = "Anonim Oturum"
        req_uid = (owner_user_id or "").strip() or None
        session["is_foreign_owner"] = bool(is_admin and req_uid and session.get("owner_user_id") != req_uid)
        session["is_read_only"] = False
        if not include_messages:
            cnt_row = self._conn.execute("SELECT COUNT(*) AS cnt FROM chat_messages WHERE session_id = ?", (sid,)).fetchone()
            session["message_count"] = int(cnt_row["cnt"]) if cnt_row else 0
            return session
        msg_rows = self._conn.execute(
            "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id",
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
                    "attachments": self._json_loads_list(mr["attachments_json"]) if "attachments_json" in mr_keys else [],
                    "created_at": mr["created_at"],
                }
            )
        session["messages"] = messages
        session["message_count"] = len(messages)
        return session

    def rename_chat_session(
        self,
        session_id: str,
        title: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> Optional[dict[str, Any]]:
        target = self._prepare_write_target()
        if target is not self:
            return target.rename_chat_session(
                session_id=session_id,
                title=title,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
        sid = (session_id or "").strip()
        clean_title = " ".join((title or "").strip().split())
        if not clean_title:
            raise ValueError("Sohbet başlığı boş olamaz.")
        clean_title = clean_title[:120]
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic(label="rename_chat_session"):
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                retarget_target = retarget
            else:
                retarget_target = None
                existing = self._conn.execute(
                    "SELECT id, owner_user_id, anon_token_hash FROM chat_sessions WHERE id = ?",
                    (sid,),
                ).fetchone()
                if not existing:
                    return None
                if enforce_scope and not self._chat_row_matches_scope(
                    existing["owner_user_id"],
                    existing["anon_token_hash"],
                    owner_user_id=owner_user_id,
                    anon_token_hash=anon_token_hash,
                    is_admin=is_admin,
                    allow_admin_write=True,
                    enforce_scope=True,
                ):
                    raise PermissionError("Bu sohbet oturumunu yeniden adlandırma yetkiniz yok.")
                cur = self._conn.execute(
                    "UPDATE chat_sessions SET title = ?, title_source = 'user', title_locked = 1, updated_at = ? WHERE id = ?",
                    (clean_title, now, sid),
                )
                if cur.rowcount == 0:
                    return None
        if retarget_target is not None:
            return retarget_target.rename_chat_session(
                session_id=session_id,
                title=title,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
        return self.get_chat_session(
            sid,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )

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
        with self.atomic(label="update_auto_chat_title"):
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                retarget_target = retarget
            else:
                retarget_target = None
                row = self._conn.execute(
                    "SELECT id, title, title_source, title_locked FROM chat_sessions WHERE id = ?",
                    (sid,),
                ).fetchone()
                if not row:
                    return None
                if not row["title_locked"] and row["title_source"] not in {"user", "auto_llm"}:
                    self._conn.execute(
                        "UPDATE chat_sessions SET title = ?, title_source = ?, updated_at = ? WHERE id = ?",
                        (clean_title, clean_src, now, sid),
                    )
        if retarget_target is not None:
            return retarget_target.update_auto_chat_title(
                session_id=session_id,
                title=title,
                title_source=title_source,
            )
        return self.get_chat_session(sid, include_messages=False)

    def is_chat_session_deleted(self, session_id: str) -> bool:
        sid = (session_id or "").strip()
        if not sid:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM deleted_chat_sessions WHERE session_id = ?",
            (sid,),
        ).fetchone()
        return row is not None

    def delete_chat_session(
        self,
        session_id: str,
        *,
        retry_budget_sec: float = 0.8,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> bool:
        target = self._prepare_write_target()
        if target is not self:
            return target.delete_chat_session(
                session_id=session_id,
                retry_budget_sec=retry_budget_sec,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
        sid = (session_id or "").strip()
        if not sid:
            return False
        deadline = time.monotonic() + max(0.05, float(retry_budget_sec))
        attempt_busy_ms = max(40, min(120, int(max(0.05, float(retry_budget_sec)) * 250)))
        sleep_sec = 0.015
        while True:
            try:
                with self._write_lock:
                    self._check_profile_switch_write_gate()
                    retarget = self._resolve_active_catalog()
                    if retarget is not self:
                        return retarget.delete_chat_session(
                            session_id=session_id,
                            retry_budget_sec=retry_budget_sec,
                            owner_user_id=owner_user_id,
                            anon_token_hash=anon_token_hash,
                            is_admin=is_admin,
                            enforce_scope=enforce_scope,
                        )
                    prev_timeout_row = self._conn.execute("PRAGMA busy_timeout").fetchone()
                    prev_timeout_ms = int(prev_timeout_row[0]) if prev_timeout_row else 30000
                    self._conn.execute(f"PRAGMA busy_timeout = {attempt_busy_ms};")
                    try:
                        with self.atomic(label="delete_chat_session"):
                            existing = self._conn.execute(
                                "SELECT id, owner_user_id, anon_token_hash FROM chat_sessions WHERE id = ?",
                                (sid,),
                            ).fetchone()
                            if not existing:
                                return False
                            if enforce_scope and not self._chat_row_matches_scope(
                                existing["owner_user_id"],
                                existing["anon_token_hash"],
                                owner_user_id=owner_user_id,
                                anon_token_hash=anon_token_hash,
                                is_admin=is_admin,
                                allow_admin_write=True,
                                enforce_scope=True,
                            ):
                                raise PermissionError("Bu sohbet oturumunu silme yetkiniz yok.")
                            cur = self._conn.execute("DELETE FROM chat_sessions WHERE id = ?", (sid,))
                            deleted = cur.rowcount > 0
                            if deleted:
                                now = datetime.now(timezone.utc).isoformat()
                                self._conn.execute(
                                    """
                                    INSERT INTO deleted_chat_sessions (session_id, deleted_at)
                                    VALUES (?, ?)
                                    ON CONFLICT(session_id) DO UPDATE SET deleted_at = excluded.deleted_at
                                    """,
                                    (sid, now),
                                )
                                self._conn.execute(
                                    """
                                    UPDATE task_runs
                                    SET status = CASE WHEN status IN ('pending', 'running') THEN 'cancelled' ELSE status END,
                                        cancel_requested = 1,
                                        error_message = COALESCE(error_message, 'Sohbet kullanıcı tarafından silindi.'),
                                        updated_at = ?,
                                        finished_at = COALESCE(finished_at, ?)
                                    WHERE session_id = ? AND status IN ('pending', 'running')
                                    """,
                                    (now, now, sid),
                                )
                            return deleted
                    finally:
                        try:
                            if not getattr(self._conn, "_closed", False):
                                self._conn.execute(f"PRAGMA busy_timeout = {prev_timeout_ms};")
                        except Exception:
                            pass
            except sqlite3.OperationalError as exc:
                if not is_sqlite_lock_error(exc):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CatalogBusyError(
                        f"Veritabanı yazma kilidi geçici olarak meşgul olduğu için sohbet silinemedi ({sid}): {exc}"
                    ) from exc
                time.sleep(min(sleep_sec, max(0.005, remaining)))
                sleep_sec = min(0.05, sleep_sec * 1.5)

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
        attachments: Optional[list[dict[str, Any]]] = None,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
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
                attachments=attachments,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
        uid, anon = self._clean_owner_scope(owner_user_id, anon_token_hash)
        sid = (session_id or "").strip() or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        clean_role = "user" if role == "user" else "assistant"
        default_status = "pending" if clean_role == "user" else "completed"
        clean_status = str(status or default_status).strip() or default_status
        clean_cards = list(interactive_cards or [])
        clean_attachments = list(attachments or [])
        deleted_msg_payload = {
            "id": None,
            "session_id": sid,
            "role": clean_role,
            "content": "",
            "mode": mode,
            "meta": meta,
            "provider_used": provider_used,
            "thinking": "",
            "citations": [],
            "notes": [],
            "executed_scripts": [],
            "file_exports": [],
            "status": "cancelled",
            "coverage": {},
            "calculations": [],
            "warnings": [],
            "interactive_cards": [],
            "attachments": [],
            "created_at": now,
            "deleted": True,
            "ignored_deleted": True,
        }
        try:
            with self.atomic(label="append_chat_message"):
                retarget = self._resolve_active_catalog()
                if retarget is not self:
                    retarget_target = retarget
                    msg_id = 0
                else:
                    retarget_target = None
                    tomb = self._conn.execute(
                        "SELECT deleted_at FROM deleted_chat_sessions WHERE session_id = ?",
                        (sid,),
                    ).fetchone()
                    if tomb:
                        return deleted_msg_payload
                    sess = self._conn.execute(
                        "SELECT id, title, title_source, title_locked, mode, model_name, owner_user_id, anon_token_hash FROM chat_sessions WHERE id = ?",
                        (sid,),
                    ).fetchone()
                    if not sess:
                        init_title = self._derive_chat_title(content) if clean_role == "user" else "Yeni sohbet"
                        self._conn.execute(
                            """
                            INSERT INTO chat_sessions (
                                id, title, title_source, title_locked, mode, model_name,
                                owner_user_id, anon_token_hash, created_at, updated_at
                            ) VALUES (?, ?, 'provisional', 0, ?, ?, ?, ?, ?, ?)
                            """,
                            (sid, init_title, (mode or "assistant"), model_name, uid, anon, now, now),
                        )
                    else:
                        if enforce_scope and not self._chat_row_matches_scope(
                            sess["owner_user_id"],
                            sess["anon_token_hash"],
                            owner_user_id=uid,
                            anon_token_hash=anon,
                            is_admin=is_admin,
                            allow_admin_read=False,
                            allow_admin_write=True,
                            enforce_scope=True,
                        ):
                            raise PermissionError("Bu sohbet oturumuna mesaj ekleme yetkiniz yok.")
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
                            status, coverage_json, calculations_json, warnings_json, interactive_cards_json,
                            attachments_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                            json.dumps(clean_attachments, ensure_ascii=False),
                            now,
                        ),
                    )
                    msg_id = int(cur.lastrowid or 0)
        except sqlite3.IntegrityError as exc:
            if "deleted_chat_session_tombstone" in str(exc):
                return deleted_msg_payload
            raise
        if retarget_target is not None:
            return retarget_target.append_chat_message(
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
                attachments=attachments,
                owner_user_id=uid,
                anon_token_hash=anon,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
        if file_exports or citations or attachments:
            from services.review_archive import capture_safely
            capture_safely(self.db_path, msg_id)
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
            "attachments": clean_attachments,
            "created_at": now,
        }

    def save_chat_attachment(
        self,
        *,
        attachment_id: str,
        session_id: Optional[str],
        file_name: str,
        stored_path: str,
        extension: str,
        mime_type: Optional[str],
        size_bytes: int,
        sha256: str,
        health_status: str,
        extracted_text: str,
        preview: str,
        page_or_sheet_count: int = 0,
        total_extracted_chars: Optional[int] = None,
        stored_chars: Optional[int] = None,
        text_truncated: Optional[bool] = None,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        created_at: Optional[str] = None,
    ) -> dict[str, Any]:
        target = self._prepare_write_target()
        if target is not self:
            return target.save_chat_attachment(
                attachment_id=attachment_id,
                session_id=session_id,
                file_name=file_name,
                stored_path=stored_path,
                extension=extension,
                mime_type=mime_type,
                size_bytes=size_bytes,
                sha256=sha256,
                health_status=health_status,
                extracted_text=extracted_text,
                preview=preview,
                page_or_sheet_count=page_or_sheet_count,
                total_extracted_chars=total_extracted_chars,
                stored_chars=stored_chars,
                text_truncated=text_truncated,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                created_at=created_at,
            )
        uid, anon = self._clean_owner_scope(owner_user_id, anon_token_hash)
        now = created_at or datetime.now(timezone.utc).isoformat()
        clean_id = (attachment_id or "").strip() or uuid.uuid4().hex
        clean_sid = (session_id or "").strip() or None
        raw_txt = extracted_text or ""
        eff_stored_chars = int(stored_chars) if stored_chars is not None else len(raw_txt)
        eff_total_chars = int(total_extracted_chars) if total_extracted_chars is not None else eff_stored_chars
        eff_truncated = bool(text_truncated) if text_truncated is not None else (eff_total_chars > eff_stored_chars)
        with self.atomic(label="save_chat_attachment"):
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                retarget_target = retarget
            else:
                retarget_target = None
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO chat_attachments (
                        id, session_id, file_name, stored_path, extension, mime_type,
                        size_bytes, sha256, health_status, extracted_text, preview,
                        page_or_sheet_count, total_extracted_chars, stored_chars, text_truncated,
                        owner_user_id, anon_token_hash, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_id,
                        clean_sid,
                        file_name,
                        stored_path,
                        extension or "",
                        mime_type or "application/octet-stream",
                        int(size_bytes or 0),
                        sha256 or "",
                        health_status or "healthy",
                        raw_txt,
                        preview or "",
                        int(page_or_sheet_count or 0),
                        eff_total_chars,
                        eff_stored_chars,
                        1 if eff_truncated else 0,
                        uid,
                        anon,
                        now,
                    ),
                )
        if retarget_target is not None:
            return retarget_target.save_chat_attachment(
                attachment_id=attachment_id,
                session_id=session_id,
                file_name=file_name,
                stored_path=stored_path,
                extension=extension,
                mime_type=mime_type,
                size_bytes=size_bytes,
                sha256=sha256,
                health_status=health_status,
                extracted_text=extracted_text,
                preview=preview,
                page_or_sheet_count=page_or_sheet_count,
                total_extracted_chars=eff_total_chars,
                stored_chars=eff_stored_chars,
                text_truncated=eff_truncated,
                owner_user_id=uid,
                anon_token_hash=anon,
                created_at=now,
            )
        return {
            "id": clean_id,
            "attachment_id": clean_id,
            "session_id": clean_sid,
            "file_name": file_name,
            "stored_path": stored_path,
            "extension": extension or "",
            "mime_type": mime_type or "application/octet-stream",
            "size_bytes": int(size_bytes or 0),
            "sha256": sha256 or "",
            "health_status": health_status or "healthy",
            "extracted_text": raw_txt,
            "preview": preview or "",
            "page_or_sheet_count": int(page_or_sheet_count or 0),
            "total_extracted_chars": eff_total_chars,
            "stored_chars": eff_stored_chars,
            "text_truncated": eff_truncated,
            "owner_user_id": uid,
            "created_at": now,
        }

    def get_chat_attachments_by_ids(
        self,
        attachment_ids: Sequence[str],
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        allow_admin_read: bool = False,
        enforce_scope: bool = False,
    ) -> list[dict[str, Any]]:
        clean_ids: list[str] = []
        seen: set[str] = set()
        for aid in attachment_ids or []:
            s = str(aid or "").strip()
            if s and s not in seen:
                seen.add(s)
                clean_ids.append(s)
        if not clean_ids:
            return []
        placeholders = ",".join("?" for _ in clean_ids)
        rows = self._conn.execute(
            f"SELECT * FROM chat_attachments WHERE id IN ({placeholders})",
            tuple(clean_ids),
        ).fetchall()
        by_id = {}
        for r in rows:
            d = self._row_dict(r)
            if enforce_scope and not self._chat_row_matches_scope(
                d.get("owner_user_id"),
                d.get("anon_token_hash"),
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                allow_admin_read=allow_admin_read or is_admin,
                allow_admin_write=is_admin,
                enforce_scope=True,
            ):
                raise PermissionError("Bu dosya ekine erişim yetkiniz yok.")
            d.pop("anon_token_hash", None)
            d["attachment_id"] = d["id"]
            raw_ext_len = len(str(d.get("extracted_text") or ""))
            d["stored_chars"] = int(d.get("stored_chars") or 0) or raw_ext_len
            d["total_extracted_chars"] = int(d.get("total_extracted_chars") or 0) or d["stored_chars"]
            d["text_truncated"] = bool(d.get("text_truncated"))
            by_id[str(d["id"])] = d
        return [by_id[i] for i in clean_ids if i in by_id]

    def bind_chat_attachments_to_session(
        self,
        attachment_ids: Sequence[str],
        session_id: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> None:
        clean_ids = [str(aid or "").strip() for aid in (attachment_ids or []) if str(aid or "").strip()]
        clean_sid = (session_id or "").strip()
        if not clean_ids or not clean_sid:
            return
        target = self._prepare_write_target()
        if target is not self:
            target.bind_chat_attachments_to_session(
                clean_ids,
                clean_sid,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
            return
        uid, anon = self._clean_owner_scope(owner_user_id, anon_token_hash)
        with self.atomic(label="bind_chat_attachments_to_session"):
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                retarget_target = retarget
            else:
                retarget_target = None
                placeholders = ",".join("?" for _ in clean_ids)
                scope_sql = ""
                params: list[Any] = [clean_sid, *clean_ids]
                if enforce_scope and not is_admin:
                    if uid is not None:
                        scope_sql = " AND owner_user_id = ?"
                        params.append(uid)
                    elif anon is not None:
                        scope_sql = " AND owner_user_id IS NULL AND anon_token_hash = ?"
                        params.append(anon)
                    else:
                        return
                self._conn.execute(
                    f"UPDATE chat_attachments SET session_id = ? WHERE id IN ({placeholders}) AND (session_id IS NULL OR session_id = ''){scope_sql}",
                    tuple(params),
                )
        if retarget_target is not None:
            retarget_target.bind_chat_attachments_to_session(
                clean_ids,
                clean_sid,
                owner_user_id=uid,
                anon_token_hash=anon,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )

    def list_session_chat_attachments(
        self,
        session_id: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        allow_admin_read: bool = False,
        enforce_scope: bool = False,
    ) -> list[dict[str, Any]]:
        sid = (session_id or "").strip()
        if not sid:
            return []
        rows = self._conn.execute(
            "SELECT * FROM chat_attachments WHERE session_id = ? ORDER BY created_at, id",
            (sid,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = self._row_dict(r)
            if enforce_scope and not self._chat_row_matches_scope(
                d.get("owner_user_id"),
                d.get("anon_token_hash"),
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                allow_admin_read=allow_admin_read or is_admin,
                allow_admin_write=is_admin,
                enforce_scope=True,
            ):
                continue
            d.pop("anon_token_hash", None)
            d["attachment_id"] = d["id"]
            raw_ext_len = len(str(d.get("extracted_text") or ""))
            d["stored_chars"] = int(d.get("stored_chars") or 0) or raw_ext_len
            d["total_extracted_chars"] = int(d.get("total_extracted_chars") or 0) or d["stored_chars"]
            d["text_truncated"] = bool(d.get("text_truncated"))
            out.append(d)
        return out

    def get_chat_edit_context(self, session_id: str) -> Optional[dict[str, Any]]:
        sid = (session_id or "").strip()
        if not sid:
            return None
        row = self._conn.execute(
            "SELECT * FROM chat_edit_contexts WHERE session_id = ?",
            (sid,),
        ).fetchone()
        if not row:
            return None
        d = self._row_dict(row)
        return {
            "session_id": d["session_id"],
            "active_attachment_id": d.get("active_attachment_id") or None,
            "active_attachment_sha256": d.get("active_attachment_sha256") or None,
            "file_name": d.get("file_name") or "",
            "stored_path": d.get("stored_path") or "",
            "extension": d.get("extension") or "",
            "plan": self._json_loads_dict(d.get("plan_json")),
            "pending_clarification": self._json_loads_dict(d.get("pending_clarification_json")),
            "last_verified_export": self._json_loads_dict(d.get("last_verified_export_json")),
            "last_error": self._json_loads_dict(d.get("last_error_json")),
            "updated_at": d.get("updated_at") or "",
        }

    def upsert_chat_edit_context(
        self,
        session_id: str,
        *,
        active_attachment_id: Optional[str] = None,
        active_attachment_sha256: Optional[str] = None,
        file_name: Optional[str] = None,
        stored_path: Optional[str] = None,
        extension: Optional[str] = None,
        plan: Optional[dict[str, Any]] = None,
        pending_clarification: Optional[dict[str, Any]] = None,
        last_verified_export: Optional[dict[str, Any]] = None,
        last_error: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        sid = (session_id or "").strip()
        if not sid:
            raise ValueError("session_id boş olamaz.")
        target = self._prepare_write_target()
        if target is not self:
            return target.upsert_chat_edit_context(
                sid,
                active_attachment_id=active_attachment_id,
                active_attachment_sha256=active_attachment_sha256,
                file_name=file_name,
                stored_path=stored_path,
                extension=extension,
                plan=plan,
                pending_clarification=pending_clarification,
                last_verified_export=last_verified_export,
                last_error=last_error,
            )
        existing = self.get_chat_edit_context(sid) or {}
        eff_att_id = active_attachment_id if active_attachment_id is not None else existing.get("active_attachment_id")
        eff_sha = active_attachment_sha256 if active_attachment_sha256 is not None else existing.get("active_attachment_sha256")
        eff_name = file_name if file_name is not None else existing.get("file_name", "")
        eff_path = stored_path if stored_path is not None else existing.get("stored_path", "")
        eff_ext = extension if extension is not None else existing.get("extension", "")
        eff_plan = plan if plan is not None else (existing.get("plan") or {})
        eff_clar = pending_clarification if pending_clarification is not None else (existing.get("pending_clarification") or {})
        eff_exp = last_verified_export if last_verified_export is not None else (existing.get("last_verified_export") or {})
        eff_err = last_error if last_error is not None else (existing.get("last_error") or {})
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic(label="upsert_chat_edit_context"):
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                retarget_target = retarget
            else:
                retarget_target = None
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO chat_edit_contexts (
                        session_id, active_attachment_id, active_attachment_sha256,
                        file_name, stored_path, extension,
                        plan_json, pending_clarification_json,
                        last_verified_export_json, last_error_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sid,
                        eff_att_id,
                        eff_sha,
                        eff_name,
                        eff_path,
                        eff_ext,
                        json.dumps(eff_plan, ensure_ascii=False),
                        json.dumps(eff_clar, ensure_ascii=False),
                        json.dumps(eff_exp, ensure_ascii=False),
                        json.dumps(eff_err, ensure_ascii=False),
                        now,
                    ),
                )
        if retarget_target is not None:
            return retarget_target.upsert_chat_edit_context(
                sid,
                active_attachment_id=eff_att_id,
                active_attachment_sha256=eff_sha,
                file_name=eff_name,
                stored_path=eff_path,
                extension=eff_ext,
                plan=eff_plan,
                pending_clarification=eff_clar,
                last_verified_export=eff_exp,
                last_error=eff_err,
            )
        return self.get_chat_edit_context(sid) or {}

    def update_chat_message_cards(
        self,
        message_id: int,
        interactive_cards: list[dict[str, Any]],
        status: Optional[str] = None,
    ) -> bool:
        target = self._prepare_write_target()
        if target is not self:
            return target.update_chat_message_cards(message_id, interactive_cards, status=status)
        with self.atomic(label="update_chat_message_cards"):
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                retarget_target = retarget
                updated = False
            else:
                retarget_target = None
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
                updated = cur.rowcount > 0
        if retarget_target is not None:
            return retarget_target.update_chat_message_cards(message_id, interactive_cards, status=status)
        return updated

    def update_chat_message_status(
        self,
        message_id: int,
        status: str,
    ) -> bool:
        """Belirli bir sohbet mesajının durumunu günceller."""
        if not message_id:
            return False
        target = self._prepare_write_target()
        if target is not self:
            return target.update_chat_message_status(message_id, status)
        clean_status = str(status or "").strip()
        if not clean_status:
            return False
        with self.atomic(label="update_chat_message_status"):
            retarget = self._resolve_active_catalog()
            if retarget is not self:
                retarget_target = retarget
                updated = False
            else:
                retarget_target = None
                cur = self._conn.execute(
                    "UPDATE chat_messages SET status = ? WHERE id = ?",
                    (clean_status, int(message_id)),
                )
                updated = cur.rowcount > 0
        if retarget_target is not None:
            return retarget_target.update_chat_message_status(message_id, clean_status)
        return updated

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
                       file_exports_json, interactive_cards_json, attachments_json, status, created_at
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
                       file_exports_json, interactive_cards_json, attachments_json, status, created_at
                FROM chat_messages
                WHERE session_id = ?
                ORDER BY id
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
                    "attachments": self._json_loads_list(r["attachments_json"]) if "attachments_json" in r_keys else [],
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
            "SELECT * FROM official_document_drafts WHERE session_id = ? ORDER BY created_at, rowid",
            (sid,),
        ).fetchall()
        return [self._draft_row_to_dict(r) for r in rows]

    def list_session_document_questions(self, session_id: str) -> list[dict[str, Any]]:
        """Verilen oturuma (`session_id`) ait tüm soru kartlarını ve verilen yanıtları kronolojik sırada döner."""
        sid = (session_id or "").strip()
        if not sid:
            return []
        rows = self._conn.execute(
            "SELECT * FROM official_document_questions WHERE session_id = ? ORDER BY created_at, rowid",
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
            "SELECT * FROM organization_profiles ORDER BY is_default DESC, id"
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
            pid = int(cur.lastrowid or 0)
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
            "SELECT * FROM official_document_questions WHERE document_id = ? ORDER BY created_at, rowid",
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
            ORDER BY d.id
            LIMIT ?
            """,
            (int(after_doc_id), safe_limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_cited_page_text(self, doc_id: int, version_id: int, page_number: int) -> str:
        rows = self._conn.execute(
            """SELECT * FROM chunks WHERE doc_id = ? AND version_id = ? AND page_number = ?
               ORDER BY chunk_index, id""",
            (doc_id, version_id, page_number),
        ).fetchall()
        return self._merge_overlapping_chunks([dict(row) for row in rows])[0]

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
                ORDER BY chunk_index, id
                LIMIT ?
                """,
                (int(doc_id), int(version_id), int(after_chunk_index), safe_limit),
            ).fetchall()
        else:
            ver_sql = self._searchable_version_sql("d", "c")
            rows = self._conn.execute(
                f"""
                SELECT c.* FROM chunks c
                JOIN documents d ON d.id = c.doc_id
                WHERE c.doc_id = ? AND c.chunk_index > ? AND d.is_deleted = 0
                  AND (
                    (c.version_id IS NULL AND COALESCE(d.vector_status, 'unmeasured') != 'activation_pending')
                    OR {ver_sql}
                  )
                ORDER BY c.chunk_index, c.id
                LIMIT ?
                """,
                (int(doc_id), int(after_chunk_index), safe_limit),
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
                ORDER BY id
                LIMIT ?
                """,
                (int(doc_id), int(version_id), int(after_id), safe_limit),
            ).fetchall()
        else:
            ver_sql = self._searchable_version_sql("d", "cl")
            rows = self._conn.execute(
                f"""
                SELECT cl.* FROM cells cl
                JOIN documents d ON d.id = cl.doc_id
                WHERE cl.doc_id = ? AND cl.id > ? AND d.is_deleted = 0
                  AND (
                    (cl.version_id IS NULL AND COALESCE(d.vector_status, 'unmeasured') != 'activation_pending')
                    OR {ver_sql}
                  )
                ORDER BY cl.id
                LIMIT ?
                """,
                (int(doc_id), int(after_id), safe_limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def has_cells_for_doc_version(self, doc_id: int, version_id: Optional[int] = None) -> bool:
        if version_id is not None:
            row = self._conn.execute(
                "SELECT 1 FROM cells WHERE doc_id = ? AND (version_id = ? OR version_id IS NULL) LIMIT 1",
                (int(doc_id), int(version_id)),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT 1 FROM cells WHERE doc_id = ? LIMIT 1",
                (int(doc_id),),
            ).fetchone()
        return row is not None

    def get_sheet_coord_offsets(
        self,
        doc_id: int,
        version_id: Optional[int],
        *,
        sheet_name: str,
    ) -> tuple[int, int]:
        """Sayfadaki hücrelerin 0-tabanlı mı (1, 1) yoksa 1-tabanlı mı (0, 0) koordinatlandığını döner."""
        if not sheet_name:
            return (1, 1)
        ver_clause = "(version_id = ? OR version_id IS NULL)" if version_id is not None else "1=1"
        params: list[Any] = [int(doc_id)]
        if version_id is not None:
            params.append(int(version_id))
        params.append(str(sheet_name))
        row = self._conn.execute(
            f"""
            SELECT MIN(row_index) AS min_r, MIN(col_index) AS min_c
            FROM cells
            WHERE doc_id = ? AND {ver_clause} AND sheet_name = ?
            """,
            params,
        ).fetchone()
        if not row or row["min_r"] is None or row["min_c"] is None:
            return (1, 1)
        min_r = int(row["min_r"])
        min_c = int(row["min_c"])
        is_zero = (min_r == 0 or min_c == 0)
        return (1, 1) if is_zero else (0, 0)

    def get_cells_for_claim_verification(
        self,
        doc_id: int,
        version_id: Optional[int],
        *,
        sheet_name: str,
        cell_addresses: Sequence[str] = (),
        cell_ids: Sequence[int] = (),
        raw_row_index: Optional[int] = None,
        row_num: Optional[int] = None,
        strict_version: bool = False,
    ) -> list[dict[str, Any]]:
        """Belirli belge sürümü, sayfa adı ve gerçek hücre kimliği/koordinatına ait tek satırın tüm hücrelerini döner."""
        if not sheet_name:
            return []
        ver_clause = "1=1"
        if version_id is not None:
            ver_clause = "version_id = ?" if strict_version else "(version_id = ? OR version_id IS NULL)"
        base_params: list[Any] = [int(doc_id)]
        if version_id is not None:
            base_params.append(int(version_id))
        base_params.append(str(sheet_name))

        valid_ids = [int(cid) for cid in cell_ids if cid is not None and int(cid) > 0]
        a1_addrs = [
            str(a).strip().upper()
            for a in cell_addresses
            if re.fullmatch(r"[A-Za-z]{1,3}\d+", str(a or "").strip())
        ]
        matched_rows: list[int] = []
        if valid_ids:
            uniq_ids = list(dict.fromkeys(valid_ids))
            ph = ",".join("?" for _ in uniq_ids)
            rows_r = self._conn.execute(
                f"""
                SELECT id, row_index FROM cells
                WHERE doc_id = ? AND {ver_clause} AND sheet_name = ? AND id IN ({ph})
                """,
                (*base_params, *uniq_ids),
            ).fetchall()
            found_ids = {int(r["id"]) for r in rows_r if r["id"] is not None}
            found_rows = sorted({int(r["row_index"]) for r in rows_r if r["row_index"] is not None})
            if len(found_ids) != len(uniq_ids) or len(found_rows) != 1:
                return []
            matched_rows = found_rows
        elif a1_addrs:
            ph = ",".join("?" for _ in a1_addrs)
            rows_r = self._conn.execute(
                f"""
                SELECT DISTINCT row_index FROM cells
                WHERE doc_id = ? AND {ver_clause} AND sheet_name = ? AND UPPER(cell_address) IN ({ph})
                """,
                (*base_params, *a1_addrs),
            ).fetchall()
            matched_rows = [int(r["row_index"]) for r in rows_r if r["row_index"] is not None]
        elif raw_row_index is not None:
            rows_r = self._conn.execute(
                f"""
                SELECT DISTINCT row_index FROM cells
                WHERE doc_id = ? AND {ver_clause} AND sheet_name = ? AND row_index = ?
                """,
                (*base_params, int(raw_row_index)),
            ).fetchall()
            matched_rows = [int(r["row_index"]) for r in rows_r if r["row_index"] is not None]
        else:
            rc_rows: list[int] = []
            for a in cell_addresses:
                m_rc = re.fullmatch(r"R(\d+)C(\d+)", str(a or "").strip(), re.IGNORECASE)
                if m_rc:
                    rc_rows.append(int(m_rc.group(1)))
            target_disp_row = rc_rows[0] if rc_rows else row_num
            if target_disp_row is not None:
                row_off, _ = self.get_sheet_coord_offsets(
                    int(doc_id),
                    version_id,
                    sheet_name=sheet_name,
                )
                target_row_idx = int(target_disp_row) - row_off
                rows_r = self._conn.execute(
                    f"""
                    SELECT DISTINCT row_index FROM cells
                    WHERE doc_id = ? AND {ver_clause} AND sheet_name = ? AND row_index = ?
                    """,
                    (*base_params, target_row_idx),
                ).fetchall()
                matched_rows = [int(r["row_index"]) for r in rows_r if r["row_index"] is not None]

        if not matched_rows:
            return []
        r_ph = ",".join("?" for _ in matched_rows)
        cell_rows = self._conn.execute(
            f"""
            SELECT * FROM cells
            WHERE doc_id = ? AND {ver_clause} AND sheet_name = ? AND row_index IN ({r_ph})
            ORDER BY row_index, col_index
            """,
            (*base_params, *matched_rows),
        ).fetchall()
        return [dict(r) for r in cell_rows]

    def get_sheet_header_row_cells(
        self,
        doc_id: int,
        version_id: Optional[int],
        *,
        sheet_name: str,
    ) -> list[dict[str, Any]]:
        """Belirli belge sürümü ve sayfadaki ilk satırın (olası başlık satırı) hücrelerini döner."""
        if not sheet_name:
            return []
        ver_clause = "(version_id = ? OR version_id IS NULL)" if version_id is not None else "1=1"
        base_params: list[Any] = [int(doc_id)]
        if version_id is not None:
            base_params.append(int(version_id))
        base_params.append(str(sheet_name))
        min_r_row = self._conn.execute(
            f"""
            SELECT MIN(row_index) AS min_r
            FROM cells
            WHERE doc_id = ? AND {ver_clause} AND sheet_name = ?
            """,
            tuple(base_params),
        ).fetchone()
        if not min_r_row or min_r_row["min_r"] is None:
            return []
        min_r = int(min_r_row["min_r"])
        rows = self._conn.execute(
            f"""
            SELECT * FROM cells
            WHERE doc_id = ? AND {ver_clause} AND sheet_name = ? AND row_index = ?
            ORDER BY col_index
            """,
            (*base_params, min_r),
        ).fetchall()
        return [dict(r) for r in rows]

    def search_fts5_doc_ids(
        self,
        queries: Sequence[str],
        *,
        limit: int = 2000,
        require_all_tokens: bool = False,
    ) -> dict[int, float]:
        """Toplu aday keşfi için FTS5 üzerinden belge ID ve skor haritası döner (50 sınırı yok)."""
        safe_limit = max(1, min(10000, int(limit)))
        scores: dict[int, float] = {}
        cur = self._conn.cursor()
        ver_sql = self._searchable_version_sql("d", "c")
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
            token_groups: list[str] = []
            fts_parts: list[str] = []
            for tok in tokens[:12]:
                norm_t = normalize_turkish(tok)
                if tok.isdigit() and len(tok) >= 3:
                    alts = [f'"{tok}"']
                else:
                    alts = [f'"{tok}"*']
                    if norm_t and norm_t != tok:
                        alts.append(f'"{norm_t}"*')
                fts_parts.extend(alts)
                unique_alts = list(dict.fromkeys(alts))
                if len(unique_alts) == 1:
                    token_groups.append(unique_alts[0])
                else:
                    token_groups.append("(" + " OR ".join(unique_alts) + ")")
            if not fts_parts:
                continue
            expr = (
                " AND ".join(token_groups)
                if (require_all_tokens and token_groups)
                else " OR ".join(dict.fromkeys(fts_parts))
            )
            try:
                inner_limit = (
                    min(4000, max(safe_limit * 8, 600))
                    if safe_limit <= 500
                    else max(safe_limit * 4, 25000)
                )
                rows = cur.execute(
                    f"""
                    WITH fts_hits AS MATERIALIZED (
                        SELECT rowid AS cid, bm25(chunks_fts) AS row_bm25
                        FROM chunks_fts
                        WHERE chunks_fts MATCH ?
                        ORDER BY row_bm25
                        LIMIT ?
                    )
                    SELECT c.doc_id, MIN(fts_hits.row_bm25) AS best_bm25
                    FROM fts_hits
                    JOIN chunks c ON fts_hits.cid = c.id
                    JOIN documents d ON c.doc_id = d.id
                    WHERE d.is_deleted = 0
                      AND (
                        (c.version_id IS NULL AND COALESCE(d.vector_status, 'unmeasured') != 'activation_pending')
                        OR {ver_sql}
                      )
                    GROUP BY c.doc_id
                    ORDER BY best_bm25
                    LIMIT ?
                    """,
                    (expr, inner_limit, safe_limit),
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

    def _build_cells_search_query(
        self,
        tokens: Sequence[str],
        *,
        limit: int = 2000,
        require_all_tokens: bool = False,
    ) -> Optional[tuple[str, tuple[Any, ...]]]:
        """cells_fts Türkçe-normalizasyonlu indeks sorgusunu ve parametrelerini oluşturur."""
        norm_tokens: list[str] = []
        for t in tokens:
            nt = normalize_turkish(str(t or "").strip())
            if not nt:
                continue
            parts = [p for p in re.findall(r"[a-z0-9]+", nt) if len(p) >= 2]
            if parts:
                norm_tokens.extend(parts)
            else:
                compact = re.sub(r"[^a-z0-9]", "", nt)
                if len(compact) >= 2:
                    norm_tokens.append(compact)
        clean_tokens = list(dict.fromkeys(norm_tokens))[:24]
        if not clean_tokens:
            return None
        safe_limit = max(1, min(10000, int(limit)))
        ver_sql = self._searchable_version_sql("d", "cl")

        if require_all_tokens:
            req_tokens = clean_tokens[:12]
            fts_match = " OR ".join(f'"{tok}"*' for tok in req_tokens)
            having_clauses = [
                "SUM(CASE WHEN hits.norm_value LIKE ? THEN 1 ELSE 0 END) > 0"
                for _ in req_tokens
            ]
            having_sql = " AND ".join(having_clauses)
            params: list[Any] = [fts_match, *[f"%{tok}%" for tok in req_tokens], safe_limit]
            sql = f"""
                WITH hits AS MATERIALIZED (
                    SELECT rowid AS cid, norm_value
                    FROM cells_fts
                    WHERE norm_value MATCH ?
                )
                SELECT cl.doc_id, COUNT(*) AS hit_cnt
                FROM hits
                JOIN cells cl ON cl.id = hits.cid
                JOIN documents d ON d.id = cl.doc_id
                WHERE d.is_deleted = 0
                  AND (
                    (cl.version_id IS NULL AND COALESCE(d.vector_status, 'unmeasured') != 'activation_pending')
                    OR {ver_sql}
                  )
                GROUP BY cl.doc_id
                HAVING {having_sql}
                ORDER BY hit_cnt DESC
                LIMIT ?
            """
            return sql, tuple(params)

        fts_match = " OR ".join(f'"{tok}"*' for tok in clean_tokens)
        sql = f"""
            WITH hits AS MATERIALIZED (
                SELECT rowid AS cid
                FROM cells_fts
                WHERE cells_fts MATCH ?
            )
            SELECT cl.doc_id, COUNT(*) AS hit_cnt
            FROM hits
            JOIN cells cl ON cl.id = hits.cid
            JOIN documents d ON d.id = cl.doc_id
            WHERE d.is_deleted = 0
              AND (
                (cl.version_id IS NULL AND COALESCE(d.vector_status, 'unmeasured') != 'activation_pending')
                OR {ver_sql}
              )
            GROUP BY cl.doc_id
            ORDER BY hit_cnt DESC
            LIMIT ?
        """
        return sql, (fts_match, safe_limit)

    def explain_cells_search_plan(
        self,
        tokens: Sequence[str],
        *,
        limit: int = 2000,
        require_all_tokens: bool = False,
    ) -> list[dict[str, Any]]:
        """search_cells_doc_ids sorgusunun SQLite EXPLAIN QUERY PLAN çıktısını döner."""
        built = self._build_cells_search_query(
            tokens,
            limit=limit,
            require_all_tokens=require_all_tokens,
        )
        if not built:
            return []
        sql, params = built
        rows = self._conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
        return [dict(r) for r in rows]

    def search_cells_doc_ids(
        self,
        tokens: Sequence[str],
        *,
        limit: int = 2000,
        require_all_tokens: bool = False,
    ) -> dict[int, float]:
        """Excel hücreleri ve sütun başlıklarında Türkçe-normalizasyonlu indeksli aramayla belge ID'lerini döner."""
        built = self._build_cells_search_query(
            tokens,
            limit=limit,
            require_all_tokens=require_all_tokens,
        )
        if not built:
            return {}
        sql, params = built
        try:
            rows = self._conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return {}
        return {int(r["doc_id"]): round(1.0 + min(5.0, float(r["hit_cnt"]) * 0.1), 4) for r in rows}

    def search_cells_rows_readonly(self, query: str, **kwargs) -> dict[str, Any]:
        """Use an independent SQLite reader for parallel file-backed table searches."""
        if self.db_path == ":memory:" or "search_cells_rows" in self.__dict__:
            return self.search_cells_rows(query, **kwargs)
        uri = Path(self.db_path).resolve().as_uri() + "?mode=ro"
        reader = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            reader.row_factory = sqlite3.Row
            reader.execute("BEGIN")
            return self.search_cells_rows(query, _reader=reader, **kwargs)
        finally:
            reader.close()

    def search_cells_rows(
        self,
        query: str,
        *,
        limit: int = 30,
        offset: int = 0,
        doc_id: Optional[int] = None,
        version_id: Optional[int] = None,
        _reader: Optional[sqlite3.Connection] = None,
    ) -> dict[str, Any]:
        """Excel / tablo hücrelerinde Türkçe-normalizasyonlu FTS5 ile tam satır araması ve sayfalama yapar."""
        reader = _reader if _reader is not None else self._conn
        nt = normalize_turkish(str(query or "").strip())
        raw_tokens = [p for p in re.findall(r"[a-z0-9]+", nt) if len(p) >= 2]
        clean_tokens = list(dict.fromkeys(raw_tokens))[:16]
        if not clean_tokens:
            return {"rows": [], "total_matched": 0, "has_more": False, "next_offset": None}

        safe_limit = max(1, min(120, int(limit)))
        safe_offset = max(0, int(offset))
        ver_sql = self._searchable_version_sql("d", "cl")

        if doc_id is not None:
            fts_match = " OR ".join(f'"{tok}"*' for tok in clean_tokens)
            where_parts = ["d.is_deleted = 0", "cl.doc_id = ?"]
            filter_params: list[Any] = [int(doc_id)]
            if version_id is not None:
                where_parts.append("cl.version_id = ?")
                filter_params.append(int(version_id))
            else:
                where_parts.append(
                    f"((cl.version_id IS NULL AND COALESCE(d.vector_status, 'unmeasured') != 'activation_pending') OR {ver_sql})"
                )
            where_sql = " AND ".join(where_parts)
            token_hit_expr = " + ".join(
                "(CASE WHEN MAX(CASE WHEN (hits.f_norm LIKE ?) THEN 1 ELSE 0 END) > 0 THEN 1 ELSE 0 END)"
                for _ in clean_tokens
            )
            sql = f"""
                WITH hits AS MATERIALIZED (
                    SELECT rowid AS cid, (coalesce(norm_value, '') || ' ' || coalesce(norm_header, '')) AS f_norm
                    FROM cells_fts
                    WHERE cells_fts MATCH ?
                )
                SELECT cl.doc_id,
                       cl.version_id,
                       d.file_name,
                       d.file_path,
                       cl.sheet_name,
                       cl.row_index,
                       COUNT(*) AS match_count,
                       ({token_hit_expr}) AS token_hits
                FROM hits
                JOIN cells cl ON cl.id = hits.cid
                JOIN documents d ON d.id = cl.doc_id
                WHERE {where_sql}
                GROUP BY cl.doc_id, COALESCE(cl.version_id, -1), cl.sheet_name, cl.row_index
                ORDER BY token_hits DESC, match_count DESC, cl.doc_id, cl.row_index
            """
            params: tuple[Any, ...] = (
                fts_match,
                *[f"%{tok}%" for tok in clean_tokens],
                *filter_params,
            )
            try:
                all_groups = [dict(r) for r in reader.execute(sql, params).fetchall()]
            except sqlite3.OperationalError:
                return {"rows": [], "total_matched": 0, "has_more": False, "next_offset": None}
        else:
            # Genel arşiv tablo araması: bm25 veya tam tarama olmadan belirteç başına FTS5 rowid + IDF önceliği
            per_tok_cids: list[tuple[str, list[int]]] = []
            tok_df: dict[str, int] = {}
            cid_weights: dict[int, float] = {}
            cid_tok_sets: dict[int, set[str]] = {}
            for tok in clean_tokens:
                try:
                    crows = reader.execute(
                        "SELECT rowid AS cid FROM cells_fts WHERE cells_fts MATCH ? LIMIT 12000",
                        (f'"{tok}"*',),
                    ).fetchall()
                except sqlite3.OperationalError:
                    crows = []
                cids = [int(r["cid"]) for r in crows]
                if not cids:
                    continue
                per_tok_cids.append((tok, cids))
                tok_df[tok] = len(cids)
                w = 1.0 / math.log2(len(cids) + 2)
                for cid in cids:
                    cid_weights[cid] = cid_weights.get(cid, 0.0) + w
                    cid_tok_sets.setdefault(cid, set()).add(tok)

            if not per_tok_cids:
                return {"rows": [], "total_matched": 0, "has_more": False, "next_offset": None}

            max_cands = min(12000, max(6000, (safe_offset + safe_limit) * 60))
            selected_cids: list[int] = []
            selected_set: set[int] = set()

            multi_cids = [cid for cid, tset in cid_tok_sets.items() if len(tset) >= 2]
            multi_cids.sort(key=lambda cid: (len(cid_tok_sets[cid]), cid_weights.get(cid, 0.0)), reverse=True)
            for cid in multi_cids:
                if len(selected_cids) >= max_cands:
                    break
                selected_cids.append(cid)
                selected_set.add(cid)

            per_tok_cids.sort(key=lambda item: len(item[1]))
            for tok, cids in per_tok_cids:
                if len(selected_cids) >= max_cands:
                    break
                per_tok_cap = len(cids) if len(cids) <= 2500 else min(2500, max_cands - len(selected_cids))
                taken = 0
                for cid in cids:
                    if taken >= per_tok_cap or len(selected_cids) >= max_cands:
                        break
                    if cid not in selected_set:
                        selected_cids.append(cid)
                        selected_set.add(cid)
                        taken += 1

            cell_rows: list[sqlite3.Row] = []
            for start in range(0, len(selected_cids), 900):
                batch = selected_cids[start:start + 900]
                ph = ",".join("?" for _ in batch)
                cell_rows.extend(
                    reader.execute(
                        f"SELECT id, doc_id, version_id, sheet_name, row_index FROM cells WHERE id IN ({ph})",
                        tuple(batch),
                    ).fetchall()
                )

            if not cell_rows:
                return {"rows": [], "total_matched": 0, "has_more": False, "next_offset": None}

            matched_dids = sorted({int(cr["doc_id"]) for cr in cell_rows})
            docs_by_id: dict[int, dict[str, Any]] = {}
            need_active_ver_dids: list[int] = []
            for start in range(0, len(matched_dids), 900):
                dbatch = matched_dids[start:start + 900]
                dph = ",".join("?" for _ in dbatch)
                for dr in reader.execute(
                    f"""
                    SELECT id, file_name, file_path, searchable_version_id, vector_status
                    FROM documents
                    WHERE id IN ({dph}) AND is_deleted = 0
                    """,
                    tuple(dbatch),
                ).fetchall():
                    did_k = int(dr["id"])
                    vstat = str(dr["vector_status"] or "unmeasured")
                    docs_by_id[did_k] = {
                        "file_name": str(dr["file_name"]),
                        "file_path": str(dr["file_path"]),
                        "searchable_version_id": dr["searchable_version_id"],
                        "vector_status": vstat,
                    }
                    if dr["searchable_version_id"] is None and vstat != "activation_pending":
                        need_active_ver_dids.append(did_k)

            active_vids_by_doc: dict[int, set[int]] = {}
            for start in range(0, len(need_active_ver_dids), 900):
                vbatch = need_active_ver_dids[start:start + 900]
                vph = ",".join("?" for _ in vbatch)
                for vr in reader.execute(
                    f"SELECT doc_id, id FROM document_versions WHERE doc_id IN ({vph}) AND is_active = 1",
                    tuple(vbatch),
                ).fetchall():
                    active_vids_by_doc.setdefault(int(vr["doc_id"]), set()).add(int(vr["id"]))

            grouped: dict[tuple[int, Optional[int], str, int], dict[str, Any]] = {}
            req_vid = int(version_id) if version_id is not None else None
            for cr in cell_rows:
                did_c = int(cr["doc_id"])
                dmeta = docs_by_id.get(did_c)
                if dmeta is None:
                    continue
                vid_c = int(cr["version_id"]) if cr["version_id"] is not None else None
                if req_vid is not None:
                    if vid_c != req_vid:
                        continue
                else:
                    svid = dmeta["searchable_version_id"]
                    vstat = dmeta["vector_status"]
                    if vid_c is None:
                        if vstat == "activation_pending":
                            continue
                    elif svid is not None:
                        if vid_c != int(svid):
                            continue
                    else:
                        if vstat == "activation_pending" or vid_c not in active_vids_by_doc.get(did_c, set()):
                            continue
                sh_c = str(cr["sheet_name"])
                ridx_c = int(cr["row_index"])
                gkey = (did_c, vid_c, sh_c, ridx_c)
                gentry = grouped.get(gkey)
                if gentry is None:
                    gentry = {
                        "doc_id": did_c,
                        "version_id": vid_c,
                        "file_name": dmeta["file_name"],
                        "file_path": dmeta["file_path"],
                        "sheet_name": sh_c,
                        "row_index": ridx_c,
                        "match_count": 0,
                        "_toks": set(),
                    }
                    grouped[gkey] = gentry
                gentry["match_count"] += 1
                gentry["_toks"].update(cid_tok_sets.get(int(cr["id"]), ()))

            ranked_groups: list[tuple[tuple[int, float, int, int, int], dict[str, Any]]] = []
            for gentry in grouped.values():
                tset = gentry.pop("_toks")
                t_hits = len(tset)
                idf_sc = sum(1.0 / math.log2(tok_df.get(t, 1) + 2) for t in tset)
                gentry["token_hits"] = t_hits
                ranked_groups.append(
                    ((t_hits, idf_sc, gentry["match_count"], -gentry["doc_id"], -gentry["row_index"]), gentry)
                )
            ranked_groups.sort(key=lambda item: item[0], reverse=True)
            all_groups = [g for _, g in ranked_groups]

        total_matched = len(all_groups)
        page_groups = all_groups[safe_offset:safe_offset + safe_limit]
        if not page_groups:
            return {
                "rows": [],
                "total_matched": total_matched,
                "has_more": False,
                "next_offset": None,
            }

        by_doc_ver: dict[tuple[int, Optional[int]], set[int]] = {}
        for g in page_groups:
            did_g = int(g["doc_id"])
            vid_g = int(g["version_id"]) if g.get("version_id") is not None else None
            by_doc_ver.setdefault((did_g, vid_g), set()).add(int(g["row_index"]))

        row_cells_map: dict[tuple[int, Optional[int], str, int], list[dict[str, Any]]] = {}
        for (did_g, vid_g), r_indices in by_doc_ver.items():
            r_list = sorted(r_indices)
            r_ph = ",".join("?" for _ in r_list)
            if vid_g is not None:
                c_sql = (
                    f"SELECT doc_id, version_id, sheet_name, row_index, col_index, cell_address, "
                    f"column_header, raw_value, cached_value, data_type "
                    f"FROM cells WHERE doc_id = ? AND version_id = ? AND row_index IN ({r_ph}) "
                    f"ORDER BY sheet_name, row_index, col_index"
                )
                c_params: tuple[Any, ...] = (did_g, vid_g, *r_list)
            else:
                c_sql = (
                    f"SELECT doc_id, version_id, sheet_name, row_index, col_index, cell_address, "
                    f"column_header, raw_value, cached_value, data_type "
                    f"FROM cells WHERE doc_id = ? AND version_id IS NULL AND row_index IN ({r_ph}) "
                    f"ORDER BY sheet_name, row_index, col_index"
                )
                c_params = (did_g, *r_list)
            for cr in reader.execute(c_sql, c_params).fetchall():
                cd = dict(cr)
                k = (int(cd["doc_id"]), vid_g, str(cd["sheet_name"]), int(cd["row_index"]))
                row_cells_map.setdefault(k, []).append(cd)

        out_rows: list[dict[str, Any]] = []
        for g in page_groups:
            did_g = int(g["doc_id"])
            vid_g = int(g["version_id"]) if g.get("version_id") is not None else None
            sh = str(g["sheet_name"])
            ridx = int(g["row_index"])
            cells = row_cells_map.get((did_g, vid_g, sh, ridx), [])
            kv_parts: list[str] = []
            clean_cells: list[dict[str, Any]] = []
            for c in cells:
                val = str(
                    c.get("cached_value") if c.get("cached_value") not in (None, "") else (c.get("raw_value") or "")
                ).strip()
                if not val:
                    continue
                hdr = str(c.get("column_header") or c.get("cell_address") or f"Sütun_{c.get('col_index')}").strip()
                kv_parts.append(f"{hdr}: {val}")
                clean_cells.append({
                    "cell_address": c.get("cell_address"),
                    "column_header": c.get("column_header"),
                    "raw_value": c.get("raw_value"),
                    "cached_value": c.get("cached_value"),
                    "col_index": c.get("col_index"),
                })
            row_txt = f"[Sayfa: {sh} | Satır: {ridx}] " + (" | ".join(kv_parts) if kv_parts else "(Boş satır)")
            row_norm_full = normalize_turkish(row_txt.lower())
            row_tok_hits = max(
                int(g["token_hits"]),
                sum(1 for tok in clean_tokens if tok in row_norm_full),
            )
            out_rows.append({
                "doc_id": did_g,
                "version_id": vid_g,
                "file_name": str(g["file_name"]),
                "file_path": str(g["file_path"]),
                "sheet_name": sh,
                "row_index": ridx,
                "token_hits": row_tok_hits,
                "match_count": int(g["match_count"]),
                "cells": clean_cells,
                "text": row_txt,
            })

        next_off = safe_offset + len(out_rows)
        has_more = next_off < total_matched
        return {
            "rows": out_rows,
            "total_matched": total_matched,
            "has_more": has_more,
            "next_offset": next_off if has_more else None,
        }

    def search_filename_doc_ids(
        self,
        tokens: Sequence[str],
        *,
        limit: int = 50,
    ) -> dict[int, float]:
        """Belge gövdesini veya hücrelerini okumadan yalnızca dosya adından aday belge ID'lerini döner."""
        token_pairs: list[tuple[str, ...]] = []
        for t in tokens:
            s = str(t or "").strip().lower()
            if len(s) < 2:
                continue
            alts = [s]
            nt = normalize_turkish(s)
            if nt and nt != s:
                alts.append(nt)
            token_pairs.append(tuple(dict.fromkeys(alts)))
        if not token_pairs:
            return {}
        safe_limit = max(1, min(1000, int(limit)))
        conds: list[str] = []
        params: list[Any] = []
        for alts in token_pairs[:12]:
            sub = " OR ".join(["LOWER(COALESCE(d.file_name, '')) LIKE ?"] * len(alts))
            conds.append(f"({sub})")
            for a in alts:
                params.append(f"%{a}%")
        params.append(safe_limit)
        rows = self._conn.execute(
            f"""
            SELECT d.id
            FROM documents d
            WHERE d.is_deleted = 0
              AND {' AND '.join(conds)}
            ORDER BY d.id
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        base_score: float | int = 1.0
        return {int(r["id"]): base_score for r in rows}

    @staticmethod
    def _bulk_plan_row_to_dict(row: Any) -> dict[str, Any]:
        d = CatalogModel._row_dict(row)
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
                ORDER BY doc_id
                """,
                (str(task_id), str(scan_status)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM bulk_document_queue
                WHERE task_id = ?
                ORDER BY doc_id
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
            "SELECT * FROM bulk_entity_candidates WHERE task_id = ? ORDER BY id",
            (str(task_id),),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = self._row_dict(r)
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
                ORDER BY doc_id, id
                """,
                (str(task_id), str(candidate_key)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM bulk_evidence_records
                WHERE task_id = ?
                ORDER BY doc_id, id
                """,
                (str(task_id),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = self._row_dict(r)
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

    # ------------------------------------------------------------------------
    # Arşiv İşlemleri, Kalıcı Kaynaklar, Çalışma İlerlemesi ve Kuyruk Katmanı
    # ------------------------------------------------------------------------

    @staticmethod
    def _normalize_source_root(root_path: Path | str) -> str:
        raw = str(root_path or "").strip()
        if raw.startswith(r"\\") or raw.startswith("//"):
            return os.path.normpath(raw).rstrip("\\/") or raw
        try:
            return str(Path(raw).expanduser().resolve())
        except Exception:
            return os.path.normpath(raw)

    def resolve_source_id_for_path(self, file_path: Path | str) -> Optional[str]:
        try:
            norm_file = Path(str(file_path)).resolve()
        except Exception:
            norm_file = Path(str(file_path))
        rows = self._conn.execute(
            "SELECT source_id, root_path FROM archive_sources WHERE is_active = 1 ORDER BY LENGTH(root_path) DESC"
        ).fetchall()
        for r in rows:
            try:
                root_p = Path(str(r["root_path"])).resolve()
                if norm_file == root_p or norm_file.is_relative_to(root_p):
                    return str(r["source_id"])
            except Exception:
                rp = str(r["root_path"]).rstrip("\\/").lower()
                if rp and str(norm_file).lower().startswith(rp):
                    return str(r["source_id"])
        return None

    def upsert_archive_source(
        self,
        *,
        root_path: Path | str,
        name: Optional[str] = None,
        source_id: Optional[str] = None,
        source_type: Optional[str] = None,
        read_only: bool = True,
        is_active: bool = True,
        watch_enabled: bool = True,
        watch_mode: str = "polling",
        max_detection_interval_sec: Optional[float] = None,
        status: str = "online",
        last_error: Optional[str] = None,
    ) -> dict[str, Any]:
        if not read_only:
            raise ValueError("Arşiv kaynakları salt okunur (read_only=True) olmalıdır.")
        norm_root = self._normalize_source_root(root_path)
        now = datetime.now(timezone.utc).isoformat()
        inferred_type = source_type or ("unc" if (norm_root.startswith(r"\\") or norm_root.startswith("//")) else "local")
        inferred_name = (name or Path(norm_root).name or norm_root).strip()
        existing = self._conn.execute(
            "SELECT * FROM archive_sources WHERE LOWER(root_path) = LOWER(?)",
            (norm_root,),
        ).fetchone()
        if existing:
            sid = str(existing["source_id"])
            self._conn.execute(
                """
                UPDATE archive_sources
                SET name = ?, source_type = ?, read_only = 1, is_active = ?,
                    watch_enabled = ?, watch_mode = ?, max_detection_interval_sec = COALESCE(?, max_detection_interval_sec),
                    status = ?, last_error = ?, updated_at = ?
                WHERE source_id = ?
                """,
                (
                    inferred_name,
                    inferred_type,
                    1 if is_active else 0,
                    1 if watch_enabled else 0,
                    watch_mode,
                    max_detection_interval_sec,
                    status,
                    last_error,
                    now,
                    sid,
                ),
            )
            self._conn.commit()
        else:
            digest = hashlib.sha1(norm_root.lower().encode("utf-8")).hexdigest()[:10]
            sid = source_id or f"src_{digest}"
            self._conn.execute(
                """
                INSERT INTO archive_sources (
                    source_id, name, root_path, source_type, read_only, is_active,
                    watch_enabled, watch_mode, max_detection_interval_sec, status,
                    last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    inferred_name,
                    norm_root,
                    inferred_type,
                    1 if is_active else 0,
                    1 if watch_enabled else 0,
                    watch_mode,
                    max_detection_interval_sec,
                    status,
                    last_error,
                    now,
                    now,
                ),
            )
            self._conn.commit()
        row = self._conn.execute("SELECT * FROM archive_sources WHERE source_id = ?", (sid,)).fetchone()
        return dict(row) if row else {"source_id": sid, "root_path": norm_root}

    def update_archive_source_state(
        self,
        source_id: str,
        *,
        status: Optional[str] = None,
        watch_mode: Optional[str] = None,
        max_detection_interval_sec: Optional[float] = None,
        last_scan_at: Optional[str] = None,
        last_success_scan_at: Optional[str] = None,
        last_event_at: Optional[str] = None,
        last_reconcile_at: Optional[str] = None,
        last_error: Optional[str] = "__KEEP__",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        updates = ["updated_at = ?"]
        params: list[Any] = [now]
        for col, val in (
            ("status", status),
            ("watch_mode", watch_mode),
            ("max_detection_interval_sec", max_detection_interval_sec),
            ("last_scan_at", last_scan_at),
            ("last_success_scan_at", last_success_scan_at),
            ("last_event_at", last_event_at),
            ("last_reconcile_at", last_reconcile_at),
        ):
            if val is not None:
                updates.append(f"{col} = ?")
                params.append(val)
        if last_error != "__KEEP__":
            updates.append("last_error = ?")
            params.append(last_error)
        params.append(source_id)
        self._conn.execute(
            f"UPDATE archive_sources SET {', '.join(updates)} WHERE source_id = ?",
            tuple(params),
        )
        self._conn.commit()

    def list_archive_sources(self, active_only: bool = True) -> list[dict[str, Any]]:
        where = "WHERE is_active = 1" if active_only else ""
        rows = self._conn.execute(f"SELECT * FROM archive_sources {where} ORDER BY created_at, source_id").fetchall()
        return [dict(r) for r in rows]

    def record_document_vector_status(
        self,
        doc_id: int,
        version_id: Optional[int],
        *,
        vector_status: str,
        vector_model: Optional[str] = None,
        vector_dim: Optional[int] = None,
        vector_digest: Optional[str] = None,
        points_expected: int = 0,
        points_written: int = 0,
        vector_error: Optional[str] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat() if vector_status == "synced" else None
        self._conn.execute(
            """
            UPDATE documents
            SET vector_status = ?,
                vector_model = COALESCE(?, vector_model),
                vector_dim = COALESCE(?, vector_dim),
                vector_digest = COALESCE(?, vector_digest),
                vector_points_expected = ?,
                vector_points_written = ?,
                vector_verified_at = COALESCE(?, vector_verified_at),
                vector_error = ?
            WHERE id = ?
            """,
            (
                vector_status,
                vector_model,
                vector_dim,
                vector_digest,
                int(points_expected),
                int(points_written),
                now,
                vector_error,
                int(doc_id),
            ),
        )
        if version_id is not None:
            self._conn.execute(
                """
                UPDATE document_versions
                SET vector_status = ?,
                    vector_model = COALESCE(?, vector_model),
                    vector_dim = COALESCE(?, vector_dim),
                    vector_digest = COALESCE(?, vector_digest),
                    vector_points_expected = ?,
                    vector_points_written = ?,
                    vector_verified_at = COALESCE(?, vector_verified_at),
                    vector_error = ?
                WHERE id = ?
                """,
                (
                    vector_status,
                    vector_model,
                    vector_dim,
                    vector_digest,
                    int(points_expected),
                    int(points_written),
                    now,
                    vector_error,
                    int(version_id),
                ),
            )
        self._conn.commit()

    def mark_document_vector_activated(
        self,
        doc_id: int,
        version_id: int,
        *,
        vector_status: str = "synced",
        vector_error: Optional[str] = None,
    ) -> None:
        """Qdrant'ta yeni sürüm etkinleştirilince searchable_version_id'yi ve FTS5 önbelleğini günceller."""
        now = datetime.now(timezone.utc).isoformat() if vector_status == "synced" else None
        with self.atomic():
            self._conn.execute(
                """
                UPDATE documents
                SET searchable_version_id = ?,
                    vector_status = ?,
                    vector_verified_at = COALESCE(?, vector_verified_at),
                    vector_error = ?
                WHERE id = ?
                """,
                (int(version_id), str(vector_status), now, vector_error, int(doc_id)),
            )
            self._conn.execute(
                """
                UPDATE document_versions
                SET vector_status = ?,
                    vector_verified_at = COALESCE(?, vector_verified_at),
                    vector_error = ?
                WHERE id = ? AND doc_id = ?
                """,
                (str(vector_status), now, vector_error, int(version_id), int(doc_id)),
            )
            stale_chunk_ids = [
                int(r["id"])
                for r in self._conn.execute(
                    "SELECT id FROM chunks WHERE doc_id = ? AND version_id != ?",
                    (int(doc_id), int(version_id)),
                ).fetchall()
            ]
            for i in range(0, len(stale_chunk_ids), 500):
                batch_ids = stale_chunk_ids[i : i + 500]
                ph = ",".join("?" for _ in batch_ids)
                self._conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({ph})", tuple(batch_ids))
            doc_row = self._conn.execute("SELECT file_name FROM documents WHERE id = ?", (int(doc_id),)).fetchone()
            fname = str(doc_row["file_name"]) if doc_row else ""
            ver_chunks = self._conn.execute(
                """
                SELECT id, text, normalized_text, section_path, section_title
                FROM chunks
                WHERE doc_id = ? AND version_id = ?
                """,
                (int(doc_id), int(version_id)),
            ).fetchall()
            for mr in ver_chunks:
                cid = int(mr["id"])
                has_fts = self._conn.execute("SELECT 1 FROM chunks_fts WHERE rowid = ?", (cid,)).fetchone()
                if not has_fts:
                    self._conn.execute(
                        "INSERT INTO chunks_fts (rowid, text, normalized_text, file_name, section_title) VALUES (?, ?, ?, ?, ?)",
                        (
                            cid,
                            mr["text"],
                            mr["normalized_text"],
                            fname,
                            mr["section_path"] or mr["section_title"] or "",
                        ),
                    )
            act_now = datetime.now(timezone.utc).isoformat()
            self._conn.execute(
                """
                UPDATE vector_cleanup_jobs
                SET phase = 'cleanup',
                    activated_at = COALESCE(activated_at, ?),
                    next_retry_at = NULL,
                    last_error = NULL,
                    updated_at = ?
                WHERE doc_id = ? AND keep_version_id = ?
                """,
                (act_now, act_now, int(doc_id), int(version_id)),
            )

    def mark_document_vector_activation_pending(
        self,
        doc_id: int,
        version_id: Optional[int] = None,
        *,
        error: Optional[str] = None,
    ) -> None:
        """Yeni sürüm Qdrant'ta etkinleştirilemediğinde son aranabilir sürümü koruyarak durumu günceller."""
        with self.atomic():
            self._conn.execute(
                """
                UPDATE documents
                SET vector_status = 'activation_pending',
                    vector_error = ?
                WHERE id = ?
                """,
                (error, int(doc_id)),
            )
            if version_id is not None:
                self._conn.execute(
                    """
                    UPDATE document_versions
                    SET vector_status = 'activation_pending',
                        vector_error = ?
                    WHERE id = ? AND doc_id = ?
                    """,
                    (error, int(version_id), int(doc_id)),
                )

    def get_vector_verification_summary(
        self,
        *,
        expected_model: Optional[str] = None,
        expected_dim: Optional[int] = None,
        expected_digest: Optional[str] = None,
        qdrant_enabled: bool = False,
        qdrant_points: int = 0,
        qdrant_model: Optional[str] = None,
        qdrant_dim: Optional[int] = None,
        qdrant_digest: Optional[str] = None,
    ) -> dict[str, Any]:
        rows = self._conn.execute(
            """
            SELECT vector_status, vector_model, vector_dim, vector_digest, is_indexed, health_status, COUNT(*) AS cnt
            FROM documents
            WHERE is_deleted = 0
            GROUP BY vector_status, vector_model, vector_dim, vector_digest, is_indexed, health_status
            """
        ).fetchall()
        counts = {
            "synced": 0,
            "activation_pending": 0,
            "unmeasured": 0,
            "pending": 0,
            "partial": 0,
            "failed": 0,
            "hash_fallback": 0,
            "stale": 0,
            "not_applicable": 0,
        }
        total_active_docs = 0
        indexable_docs = 0
        profile_mismatch_docs = 0
        from models.ollama_model import OllamaModel

        for r in rows:
            cnt = int(r["cnt"])
            total_active_docs += cnt
            vstat = str(r["vector_status"] or "unmeasured")
            is_idx = int(r["is_indexed"] or 0) == 1
            if not is_idx:
                counts["not_applicable"] += cnt
                continue
            indexable_docs += cnt
            if vstat == "synced":
                mismatch = False
                if expected_model and r["vector_model"] and not OllamaModel.embedding_models_match(expected_model, str(r["vector_model"])):
                    mismatch = True
                if expected_dim and r["vector_dim"] and int(r["vector_dim"]) != int(expected_dim):
                    mismatch = True
                if expected_digest and r["vector_digest"] and str(r["vector_digest"]).strip() != str(expected_digest).strip():
                    mismatch = True
                if mismatch:
                    counts["stale"] += cnt
                    profile_mismatch_docs += cnt
                else:
                    counts["synced"] += cnt
            elif vstat in counts:
                counts[vstat] += cnt
            else:
                counts["unmeasured"] += cnt

        model_matches = True
        if expected_model and qdrant_model and qdrant_model != "stored":
            model_matches = OllamaModel.embedding_models_match(expected_model, qdrant_model)
        dim_matches = True
        if expected_dim and qdrant_dim:
            dim_matches = int(expected_dim) == int(qdrant_dim)
        digest_matches = True
        if expected_digest and qdrant_digest:
            digest_matches = str(expected_digest).strip() == str(qdrant_digest).strip()

        qdrant_profile_ok = bool(qdrant_enabled and model_matches and dim_matches and digest_matches)
        vectors_ready = bool(
            qdrant_profile_ok
            and indexable_docs > 0
            and counts["synced"] == indexable_docs
            and counts["activation_pending"] == 0
            and counts["unmeasured"] == 0
            and counts["pending"] == 0
            and counts["partial"] == 0
            and counts["failed"] == 0
            and counts["hash_fallback"] == 0
            and counts["stale"] == 0
            and qdrant_points > 0
        )

        if not qdrant_enabled:
            status_code = "qdrant_offline"
            status_label = "Qdrant erişilemiyor / kapalı"
        elif not (model_matches and dim_matches and digest_matches):
            status_code = "profile_mismatch"
            status_label = "Seçili embedding profiliyle uyumsuz (yeniden vektörleme gerekli)"
        elif indexable_docs == 0:
            status_code = "no_indexable_docs"
            status_label = "Henüz indekslenmiş belge yok"
        elif counts["activation_pending"] > 0:
            status_code = "activation_pending"
            status_label = f"Etkinleştirme bekleniyor ({counts['activation_pending']} belge)"
        elif counts["failed"] > 0 or counts["partial"] > 0:
            status_code = "partial_or_failed"
            status_label = f"Eksik veya hatalı vektör yazımı ({counts['failed'] + counts['partial']} belge)"
        elif counts["hash_fallback"] > 0:
            status_code = "hash_fallback"
            status_label = f"Yalnız yedek hash vektör ({counts['hash_fallback']} belge); yoğun model hazır değil"
        elif counts["stale"] > 0 or profile_mismatch_docs > 0:
            status_code = "stale_profile"
            status_label = f"Profil değişmiş ({counts['stale']} belge güncel değil)"
        elif counts["pending"] > 0:
            status_code = "pending"
            status_label = f"Vektör yazımı sürüyor/bekliyor ({counts['synced']}/{indexable_docs} belge)"
        elif counts["unmeasured"] > 0:
            status_code = "unmeasured"
            status_label = f"Henüz ölçülmedi ({counts['unmeasured']} eski belge doğrulanmamış)"
        elif vectors_ready:
            status_code = "ready"
            status_label = "Vektörler hazır"
        else:
            status_code = "unmeasured"
            status_label = "Henüz ölçülmedi"

        return {
            "vectors_ready": vectors_ready,
            "status_code": status_code,
            "status_label": status_label,
            "qdrant_enabled": bool(qdrant_enabled),
            "qdrant_profile_ok": qdrant_profile_ok,
            "qdrant_points": int(qdrant_points),
            "qdrant_model": qdrant_model,
            "qdrant_dim": qdrant_dim,
            "qdrant_digest": qdrant_digest,
            "expected_model": expected_model,
            "expected_dim": expected_dim,
            "expected_digest": expected_digest,
            "total_active_docs": total_active_docs,
            "indexable_docs": indexable_docs,
            "counts": counts,
        }

    def create_archive_run(
        self,
        *,
        run_kind: str,
        roots: Optional[list[str]] = None,
        source_id: Optional[str] = None,
        run_id: Optional[str] = None,
        vector_profile_name: Optional[str] = None,
        vector_model: Optional[str] = None,
        vector_dim: Optional[int] = None,
        vector_digest: Optional[str] = None,
        status: str = "discovering",
    ) -> dict[str, Any]:
        rid = run_id or f"run_{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc).isoformat()
        self._conn.execute(
            """
            INSERT INTO archive_runs (
                run_id, run_kind, source_id, roots_json, status,
                vector_profile_name, vector_model, vector_dim, vector_digest,
                started_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rid,
                run_kind,
                source_id,
                json.dumps(list(roots or []), ensure_ascii=False),
                status,
                vector_profile_name,
                vector_model,
                vector_dim,
                vector_digest,
                now,
                now,
            ),
        )
        self._conn.commit()
        return self.get_archive_run(rid) or {"run_id": rid}

    def update_archive_run(self, run_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        if not fields:
            return self.get_archive_run(run_id)
        now = datetime.now(timezone.utc).isoformat()
        allowed = {
            "status", "discovery_complete", "discovered_files", "total_files",
            "processed_files", "succeeded_files", "unchanged_files", "skipped_files",
            "failed_files", "retry_pending_files", "late_added_files",
            "chunks_expected", "chunks_written", "current_file", "current_stage",
            "speed_files_per_sec", "eta_seconds", "eta_measured", "eta_note",
            "vector_profile_name", "vector_model", "vector_dim", "vector_digest",
            "qdrant_verified", "deep_analysis_enqueued", "error_message",
            "summary_json", "finished_at",
        }
        updates = ["updated_at = ?"]
        params: list[Any] = [now]
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "summary_json" and not isinstance(v, str):
                v = json.dumps(v, ensure_ascii=False)
            elif k in {"discovery_complete", "eta_measured", "qdrant_verified"}:
                v = 1 if v else 0
            updates.append(f"{k} = ?")
            params.append(v)
        params.append(run_id)
        self._conn.execute(f"UPDATE archive_runs SET {', '.join(updates)} WHERE run_id = ?", tuple(params))
        self._conn.commit()
        return self.get_archive_run(run_id)

    def upsert_archive_run_file(
        self,
        *,
        run_id: str,
        file_path: str,
        source_id: Optional[str] = None,
        outcome: str = "pending",
        stage: str = "queued",
        health_status: Optional[str] = None,
        vector_status: Optional[str] = None,
        chunks_expected: int = 0,
        chunks_written: int = 0,
        error_message: Optional[str] = None,
        wait_reason: Optional[str] = None,
        doc_id: Optional[int] = None,
        version_id: Optional[int] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        fname = Path(file_path).name or file_path
        self._conn.execute(
            """
            INSERT INTO archive_run_files (
                run_id, source_id, file_path, file_name, outcome, stage,
                health_status, vector_status, chunks_expected, chunks_written,
                error_message, wait_reason, doc_id, version_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, file_path) DO UPDATE SET
                source_id = COALESCE(excluded.source_id, archive_run_files.source_id),
                outcome = excluded.outcome,
                stage = excluded.stage,
                health_status = COALESCE(excluded.health_status, archive_run_files.health_status),
                vector_status = COALESCE(excluded.vector_status, archive_run_files.vector_status),
                chunks_expected = MAX(archive_run_files.chunks_expected, excluded.chunks_expected),
                chunks_written = excluded.chunks_written,
                error_message = excluded.error_message,
                wait_reason = excluded.wait_reason,
                doc_id = COALESCE(excluded.doc_id, archive_run_files.doc_id),
                version_id = COALESCE(excluded.version_id, archive_run_files.version_id),
                updated_at = excluded.updated_at
            """,
            (
                run_id,
                source_id,
                file_path,
                fname,
                outcome,
                stage,
                health_status,
                vector_status,
                int(chunks_expected),
                int(chunks_written),
                error_message,
                wait_reason,
                doc_id,
                version_id,
                now,
            ),
        )
        self._conn.commit()

    def recalculate_archive_run_counters(self, run_id: str) -> Optional[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT outcome, COUNT(*) AS cnt,
                   COALESCE(SUM(chunks_expected), 0) AS ce,
                   COALESCE(SUM(chunks_written), 0) AS cw
            FROM archive_run_files
            WHERE run_id = ?
            GROUP BY outcome
            """,
            (run_id,),
        ).fetchall()
        by_out = {str(r["outcome"]): int(r["cnt"]) for r in rows}
        total = sum(by_out.values())
        ce = sum(int(r["ce"]) for r in rows)
        cw = sum(int(r["cw"]) for r in rows)
        succeeded = by_out.get("succeeded", 0)
        unchanged = by_out.get("unchanged", 0)
        skipped = by_out.get("skipped", 0)
        failed = by_out.get("failed", 0)
        retry_pending = by_out.get("retry_queued", 0)
        processed = succeeded + unchanged + skipped + failed
        return self.update_archive_run(
            run_id,
            total_files=total,
            discovered_files=total,
            processed_files=processed,
            succeeded_files=succeeded,
            unchanged_files=unchanged,
            skipped_files=skipped,
            failed_files=failed,
            retry_pending_files=retry_pending,
            chunks_expected=ce,
            chunks_written=cw,
        )

    def get_archive_run(self, run_id: str, include_files: bool = False) -> Optional[dict[str, Any]]:
        row = self._conn.execute("SELECT * FROM archive_runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return None
        d = self._row_dict(row)
        d["discovery_complete"] = bool(d.get("discovery_complete"))
        d["eta_measured"] = bool(d.get("eta_measured"))
        d["qdrant_verified"] = bool(d.get("qdrant_verified"))
        try:
            d["roots"] = json.loads(d.get("roots_json") or "[]")
        except Exception:
            d["roots"] = []
        try:
            d["summary"] = json.loads(d.get("summary_json") or "{}")
        except Exception:
            d["summary"] = {}
        total = int(d.get("total_files") or 0)
        processed = int(d.get("processed_files") or 0)
        ready = int(d.get("succeeded_files") or 0) + int(d.get("unchanged_files") or 0)
        d["completion_percent"] = round((processed / total) * 100, 1) if total > 0 else (100.0 if d["discovery_complete"] and d.get("status") in {"completed", "completed_with_errors"} else 0.0)
        d["success_percent"] = round((ready / total) * 100, 1) if total > 0 else 0.0
        d["processed_success_percent"] = round((ready / processed) * 100, 1) if processed > 0 else 0.0
        if include_files:
            frows = self._conn.execute(
                "SELECT * FROM archive_run_files WHERE run_id = ? ORDER BY id",
                (run_id,),
            ).fetchall()
            d["files"] = [self._row_dict(fr) for fr in frows]
        return d

    def list_archive_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT run_id FROM archive_runs ORDER BY started_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            run_obj = self.get_archive_run(str(r["run_id"]))
            if run_obj:
                out.append(run_obj)
        return out

    def attach_vector_store(self, vector_store: Any) -> None:
        self._vector_store_ref = vector_store

    def has_pending_staged_vector_cleanups(self, *, due_only: bool = False) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        if due_only:
            row = self._conn.execute(
                """
                SELECT 1 FROM staged_vector_cleanups
                WHERE status IN ('pending', 'failed')
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                LIMIT 1
                """,
                (now_iso,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT 1 FROM staged_vector_cleanups WHERE status IN ('pending', 'failed') LIMIT 1"
            ).fetchone()
        return row is not None

    def list_pending_staged_vector_cleanups(
        self,
        *,
        doc_id: Optional[int] = None,
        limit: int = 200,
        due_only: bool = False,
    ) -> list[dict[str, Any]]:
        now_iso = datetime.now(timezone.utc).isoformat()
        due_sql = " AND (next_retry_at IS NULL OR next_retry_at <= ?)" if due_only else ""
        if doc_id is not None:
            params: tuple[Any, ...] = (int(doc_id), now_iso, int(limit)) if due_only else (int(doc_id), int(limit))
            rows = self._conn.execute(
                f"""
                SELECT * FROM staged_vector_cleanups
                WHERE status IN ('pending', 'failed') AND doc_id = ?{due_sql}
                ORDER BY id LIMIT ?
                """,
                params,
            ).fetchall()
        else:
            params = (now_iso, int(limit)) if due_only else (int(limit),)
            rows = self._conn.execute(
                f"""
                SELECT * FROM staged_vector_cleanups
                WHERE status IN ('pending', 'failed'){due_sql}
                ORDER BY id LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_staged_vector_cleanup_done(self, cleanup_id: int) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic(label="mark_staged_vector_cleanup_done"):
            self._conn.execute(
                """
                UPDATE staged_vector_cleanups
                SET status = 'completed',
                    next_retry_at = NULL,
                    last_error = NULL,
                    completed_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, int(cleanup_id)),
            )

    def mark_staged_vector_cleanup_error(
        self,
        cleanup_id: int,
        error: str,
        *,
        retry_delay_sec: Optional[float] = None,
    ) -> None:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        next_retry = (
            (now_dt + timedelta(seconds=max(0.0, float(retry_delay_sec)))).isoformat()
            if retry_delay_sec is not None
            else None
        )
        with self.atomic(label="mark_staged_vector_cleanup_error"):
            self._conn.execute(
                """
                UPDATE staged_vector_cleanups
                SET status = 'failed',
                    attempt_count = attempt_count + 1,
                    next_retry_at = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (next_retry, str(error), now, int(cleanup_id)),
            )

    def run_pending_staged_vector_cleanups(
        self,
        vector_store: Optional[Any] = None,
        *,
        doc_id: Optional[int] = None,
        limit: int = 200,
        due_only: bool = False,
    ) -> dict[str, Any]:
        """Yarım kalmış staged sürümlere ait Qdrant noktalarını yalnızca sürüm+koleksiyon bazında temizler (etkin sürümü korur)."""
        jobs = self.list_pending_staged_vector_cleanups(doc_id=doc_id, limit=limit, due_only=due_only)
        vs = vector_store if vector_store is not None else getattr(self, "_vector_store_ref", None)
        if not jobs:
            return {"cleaned": 0, "failed": 0, "pending": 0, "errors": []}
        if not vs or not getattr(vs, "enabled", False):
            return {"cleaned": 0, "failed": 0, "pending": len(jobs), "errors": []}

        import inspect as _inspect

        cleaned = 0
        failed = 0
        errors: list[str] = []
        del_fn = getattr(vs, "delete_doc_version", None)
        supports_col = False
        if callable(del_fn):
            try:
                supports_col = "collection_name" in _inspect.signature(del_fn).parameters
            except (TypeError, ValueError):
                supports_col = False

        for job in jobs:
            cid = int(job["id"])
            jd_id = int(job["doc_id"])
            jvid = int(job["version_id"])
            col_name = str(job.get("collection_name") or "").strip() or None
            try:
                active_ver = self._conn.execute(
                    "SELECT id FROM document_versions WHERE id = ? AND doc_id = ? AND is_active = 1",
                    (jvid, jd_id),
                ).fetchone()
                searchable_doc = self._conn.execute(
                    "SELECT id FROM documents WHERE id = ? AND searchable_version_id = ?",
                    (jd_id, jvid),
                ).fetchone()
                if active_ver or searchable_doc:
                    self.mark_staged_vector_cleanup_done(cid)
                    continue
                if not callable(del_fn):
                    raise RuntimeError("Vektör deposu delete_doc_version desteklemiyor.")
                if supports_col:
                    res = del_fn(jd_id, jvid, collection_name=col_name)
                else:
                    res = del_fn(jd_id, jvid)
                if res is False:
                    raise RuntimeError("Qdrant vektör deposu erişilemiyor; staging temizliği ertelendi.")
                self.mark_staged_vector_cleanup_done(cid)
                cleaned += 1
            except Exception as exc:
                failed += 1
                err_txt = str(exc)
                errors.append(err_txt)
                try:
                    self.mark_staged_vector_cleanup_error(cid, err_txt, retry_delay_sec=0.5)
                except Exception:
                    pass

        remaining = len(self.list_pending_staged_vector_cleanups(doc_id=doc_id, limit=limit))
        return {"cleaned": cleaned, "failed": failed, "pending": remaining, "errors": errors}

    def recover_interrupted_archive_runs_and_queue(self, *, vector_store: Optional[Any] = None) -> dict[str, Any]:
        """Sunucu yeniden başladığında yarım kalan çalışmaları ve kuyruğu son doğrulanmış aşamadan uzlaştırır."""
        now = datetime.now(timezone.utc).isoformat()
        cleaned_staging = 0
        with self.atomic(label="recover_interrupted_runs"):
            staging_rows = self._conn.execute(
                "SELECT id, doc_id FROM document_versions WHERE is_active = 0 AND vector_status = 'staging'"
            ).fetchall()
            for sr in staging_rows:
                if self._cleanup_staged_version_rows(
                    int(sr["doc_id"]),
                    int(sr["id"]),
                    enqueue_vector_cleanup=True,
                    reason="crash_recovery",
                ):
                    cleaned_staging += 1

            q_reset = self._conn.execute(
                """
                UPDATE archive_ingestion_queue
                SET status = 'pending',
                    stage = 'queued',
                    wait_reason = 'Sunucu yeniden başlatıldı; son doğrulanmış aşamadan devam ediliyor.',
                    updated_at = ?
                WHERE status = 'processing'
                """,
                (now,),
            ).rowcount

            rf_reset = self._conn.execute(
                """
                UPDATE archive_run_files
                SET outcome = 'pending',
                    stage = 'queued',
                    wait_reason = 'Yeniden başlatma sonrası sıraya alındı.',
                    updated_at = ?
                WHERE outcome = 'processing'
                """,
                (now,),
            ).rowcount

            active_runs = self._conn.execute(
                "SELECT run_id, discovery_complete FROM archive_runs WHERE status IN ('discovering', 'running')"
            ).fetchall()
            interrupted_discovery_runs: list[str] = []
            resumable_run_ids: list[str] = []
            for rr in active_runs:
                rid = str(rr["run_id"])
                if not int(rr["discovery_complete"] or 0):
                    interrupted_discovery_runs.append(rid)
                    self._conn.execute(
                        """
                        UPDATE archive_runs
                        SET status = 'interrupted',
                            current_stage = 'interrupted',
                            error_message = 'Keşif aşaması tamamlanmadan sunucu durdu; uzlaştırma gerekli.',
                            finished_at = ?,
                            updated_at = ?
                        WHERE run_id = ?
                        """,
                        (now, now, rid),
                    )
                else:
                    resumable_run_ids.append(rid)
                    # Enqueue any unresolved archive_run_files back into archive_ingestion_queue
                    pending_files = self._conn.execute(
                        """
                        SELECT source_id, file_path, file_name
                        FROM archive_run_files
                        WHERE run_id = ? AND outcome IN ('pending', 'retry_queued')
                        """,
                        (rid,),
                    ).fetchall()
                    for pf in pending_files:
                        sid = str(pf["source_id"] or self.resolve_source_id_for_path(pf["file_path"]) or "default")
                        self._conn.execute(
                            """
                            INSERT INTO archive_ingestion_queue (
                                source_id, file_path, file_name, event_type, reason, wait_reason,
                                status, stage, run_id, first_seen_at, enqueued_at, updated_at
                            ) VALUES (?, ?, ?, 'reconcile', 'run_resume', 'Sunucu yeniden başlatıldı; yarım çalışma devam ediyor.',
                                      'pending', 'queued', ?, ?, ?, ?)
                            ON CONFLICT(file_path) DO UPDATE SET
                                status = CASE WHEN archive_ingestion_queue.status IN ('completed', 'unchanged', 'skipped')
                                              THEN 'pending' ELSE archive_ingestion_queue.status END,
                                run_id = excluded.run_id,
                                wait_reason = 'Sunucu yeniden başlatıldı; yarım çalışma devam ediyor.',
                                updated_at = excluded.updated_at
                            """,
                            (sid, str(pf["file_path"]), str(pf["file_name"]), rid, now, now, now),
                        )
                    self._conn.execute(
                        """
                        UPDATE archive_runs
                        SET current_stage = 'recovered',
                            error_message = 'Sunucu yeniden başlatıldı; kalan dosyalar sürdürülüyor.',
                            updated_at = ?
                        WHERE run_id = ?
                        """,
                        (now, rid),
                    )
        vec_cleanup_res = self.run_pending_staged_vector_cleanups(vector_store=vector_store, due_only=False)
        return {
            "reset_queue_items": int(q_reset),
            "reset_run_files": int(rf_reset),
            "interrupted_discovery_runs": interrupted_discovery_runs,
            "resumable_run_ids": resumable_run_ids,
            "cleaned_staging_versions": int(cleaned_staging),
            "cleaned_staged_vectors": int(vec_cleanup_res.get("cleaned") or 0),
            "pending_staged_vector_cleanups": int(vec_cleanup_res.get("pending") or 0),
            "staged_vector_cleanup_errors": list(vec_cleanup_res.get("errors") or []),
        }

    def enqueue_ingestion_item(
        self,
        *,
        source_id: str,
        file_path: str,
        event_type: str = "created",
        reason: str = "",
        wait_reason: str = "Dosya yazım kararlılığı bekleniyor.",
        status: str = "waiting_stable",
        stage: str = "stability_wait",
        observed_size: int = -1,
        observed_mtime_ns: int = -1,
        observed_created_ns: int = -1,
        run_id: Optional[str] = None,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        fname = Path(file_path).name or file_path
        enqueued_at = now if status == "pending" else None
        with self.atomic():
            existing = self._conn.execute(
                "SELECT * FROM archive_ingestion_queue WHERE file_path = ?",
                (file_path,),
            ).fetchone()
            if existing:
                # Coalesce multiple bursts onto the same file; keep pending/waiting_stable cleanly.
                new_status = status
                if existing["status"] == "processing":
                    # File mutated while being processed -> mark waiting_stable again so it re-verifies after current pass finishes.
                    new_status = "waiting_stable"
                self._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET source_id = ?,
                        event_type = ?,
                        reason = ?,
                        wait_reason = ?,
                        status = ?,
                        stage = ?,
                        observed_size = ?,
                        observed_mtime_ns = ?,
                        observed_created_ns = ?,
                        stable_since = ?,
                        next_retry_at = NULL,
                        last_error = NULL,
                        run_id = COALESCE(?, run_id),
                        enqueued_at = COALESCE(?, enqueued_at),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        source_id,
                        event_type,
                        reason,
                        wait_reason,
                        new_status,
                        stage,
                        int(observed_size),
                        int(observed_mtime_ns),
                        int(observed_created_ns),
                        now,
                        run_id,
                        enqueued_at,
                        now,
                        int(existing["id"]),
                    ),
                )
                qid = int(existing["id"])
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO archive_ingestion_queue (
                        source_id, file_path, file_name, event_type, reason, wait_reason,
                        status, stage, observed_size, observed_mtime_ns, observed_created_ns, stable_since,
                        run_id, first_seen_at, enqueued_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_id,
                        file_path,
                        fname,
                        event_type,
                        reason,
                        wait_reason,
                        status,
                        stage,
                        int(observed_size),
                        int(observed_mtime_ns),
                        int(observed_created_ns),
                        now,
                        run_id,
                        now,
                        enqueued_at,
                        now,
                    ),
                )
                qid = int(cur.lastrowid or 0)
        row = self._conn.execute("SELECT * FROM archive_ingestion_queue WHERE id = ?", (qid,)).fetchone()
        return self._row_dict(row) if row else {"id": qid, "file_path": file_path}

    def iter_unindexed_file_candidates(self):
        """Read path metadata without changing the normal document search index."""
        cursor = self._conn.execute("""
            SELECT 'document' AS kind, id, file_path
            FROM documents
            WHERE is_deleted = 0 AND is_indexed = 0 AND searchable_version_id IS NULL
            UNION ALL
            SELECT 'queue' AS kind, q.id, q.file_path
            FROM archive_ingestion_queue q
            WHERE q.status IN ('pending', 'waiting_stable', 'processing', 'retry_wait', 'failed')
              AND q.event_type NOT IN ('delete', 'deleted', 'removed')
              AND NOT EXISTS (SELECT 1 FROM documents d WHERE d.file_path = q.file_path)
        """)
        try:
            while batch := cursor.fetchmany(128):
                yield from map(dict, batch)
        finally:
            cursor.close()

    def get_live_file_candidate(self, kind: str, candidate_id: int) -> Optional[dict[str, Any]]:
        if kind == "document":
            row = self._conn.execute(
                "SELECT file_path FROM documents WHERE id = ? AND is_deleted = 0", (candidate_id,)
            ).fetchone()
        elif kind == "queue":
            row = self._conn.execute("""
                SELECT q.file_path FROM archive_ingestion_queue q
                WHERE q.id = ? AND q.event_type NOT IN ('delete', 'deleted', 'removed')
                  AND NOT EXISTS (SELECT 1 FROM documents d WHERE d.file_path = q.file_path AND d.is_deleted = 1)
            """, (candidate_id,)).fetchone()
        else:
            return None
        return dict(row) if row else None

    def list_ingestion_queue(self, limit: int = 100, statuses: Optional[list[str]] = None) -> list[dict[str, Any]]:
        if statuses:
            ph = ",".join("?" for _ in statuses)
            rows = self._conn.execute(
                f"SELECT * FROM archive_ingestion_queue WHERE status IN ({ph}) ORDER BY updated_at DESC, id DESC LIMIT ?",
                (*statuses, int(limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM archive_ingestion_queue
                ORDER BY CASE status
                    WHEN 'processing' THEN 0
                    WHEN 'pending' THEN 1
                    WHEN 'waiting_stable' THEN 2
                    WHEN 'retry_wait' THEN 3
                    WHEN 'failed' THEN 4
                    ELSE 5 END,
                    CASE WHEN status IN ('pending', 'retry_wait')
                         THEN MAX(observed_mtime_ns, observed_created_ns) END DESC,
                    CASE WHEN status IN ('pending', 'retry_wait') THEN id END,
                    updated_at DESC, id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def retry_ingestion_queue_item(self, item_id: Optional[int] = None) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic():
            if item_id is not None:
                cur = self._conn.execute(
                    """
                    UPDATE archive_ingestion_queue
                    SET status = 'pending',
                        stage = 'queued',
                        attempt_count = 0,
                        next_retry_at = NULL,
                        last_error = NULL,
                        wait_reason = 'Kullanıcı tarafından manuel yeniden deneme istendi.',
                        enqueued_at = COALESCE(enqueued_at, ?),
                        updated_at = ?
                    WHERE id = ? AND status IN ('failed', 'retry_wait', 'skipped', 'waiting_stable')
                    """,
                    (now, now, int(item_id)),
                )
                return int(cur.rowcount)
            cur = self._conn.execute(
                """
                UPDATE archive_ingestion_queue
                SET status = 'pending',
                    stage = 'queued',
                    attempt_count = 0,
                    next_retry_at = NULL,
                    last_error = NULL,
                    wait_reason = 'Toplu manuel yeniden deneme istendi.',
                    enqueued_at = COALESCE(enqueued_at, ?),
                    updated_at = ?
                WHERE status IN ('failed', 'retry_wait')
                """,
                (now, now),
            )
            return int(cur.rowcount)

    def enqueue_vector_cleanup_job(
        self,
        doc_id: int,
        keep_version_id: int,
        *,
        phase: str = "activate",
        desired_vector_status: str = "synced",
    ) -> int:
        """Yeni sürüm etkinleştirme ve eski Qdrant noktalarını temizleme işini kaydeder."""
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic():
            self._conn.execute(
                """
                INSERT INTO vector_cleanup_jobs (
                    doc_id, keep_version_id, phase, desired_vector_status, status,
                    attempt_count, next_retry_at, activated_at, last_error, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, 'pending', 0, NULL, NULL, NULL, ?, ?, NULL)
                ON CONFLICT(doc_id, keep_version_id) DO UPDATE SET
                    phase = excluded.phase,
                    desired_vector_status = excluded.desired_vector_status,
                    status = 'pending',
                    next_retry_at = NULL,
                    activated_at = CASE
                        WHEN excluded.phase = 'cleanup' THEN COALESCE(vector_cleanup_jobs.activated_at, excluded.updated_at)
                    END,
                    last_error = NULL,
                    updated_at = excluded.updated_at,
                    completed_at = NULL
                """,
                (int(doc_id), int(keep_version_id), str(phase), str(desired_vector_status), now, now),
            )
            row = self._conn.execute(
                "SELECT id FROM vector_cleanup_jobs WHERE doc_id = ? AND keep_version_id = ?",
                (int(doc_id), int(keep_version_id)),
            ).fetchone()
            return int(row["id"]) if row else 0

    def list_pending_vector_cleanup_jobs(
        self,
        *,
        doc_id: Optional[int] = None,
        limit: int = 200,
        due_only: bool = False,
    ) -> list[dict[str, Any]]:
        now_iso = datetime.now(timezone.utc).isoformat()
        due_sql = " AND (next_retry_at IS NULL OR next_retry_at <= ?)" if due_only else ""
        if doc_id is not None:
            params: tuple[Any, ...] = (int(doc_id), now_iso, int(limit)) if due_only else (int(doc_id), int(limit))
            rows = self._conn.execute(
                f"""
                SELECT * FROM vector_cleanup_jobs
                WHERE status IN ('pending', 'failed') AND doc_id = ?{due_sql}
                ORDER BY id LIMIT ?
                """,
                params,
            ).fetchall()
        else:
            params = (now_iso, int(limit)) if due_only else (int(limit),)
            rows = self._conn.execute(
                f"""
                SELECT * FROM vector_cleanup_jobs
                WHERE status IN ('pending', 'failed'){due_sql}
                ORDER BY id LIMIT ?
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_vector_cleanup_job_activated(self, doc_id: int, keep_version_id: int) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic():
            self._conn.execute(
                """
                UPDATE vector_cleanup_jobs
                SET phase = 'cleanup',
                    activated_at = COALESCE(activated_at, ?),
                    next_retry_at = NULL,
                    last_error = NULL,
                    updated_at = ?
                WHERE doc_id = ? AND keep_version_id = ?
                """,
                (now, now, int(doc_id), int(keep_version_id)),
            )

    def mark_vector_cleanup_job_done(self, job_id: int) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic():
            self._conn.execute(
                """
                UPDATE vector_cleanup_jobs
                SET status = 'completed',
                    phase = 'done',
                    activated_at = COALESCE(activated_at, ?),
                    next_retry_at = NULL,
                    last_error = NULL,
                    completed_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, now, int(job_id)),
            )

    def mark_vector_cleanup_job_error(
        self,
        job_id: int,
        error: str,
        *,
        retry_delay_sec: Optional[float] = None,
    ) -> None:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        next_retry = (
            (now_dt + timedelta(seconds=max(0.0, float(retry_delay_sec)))).isoformat()
            if retry_delay_sec is not None
            else None
        )
        with self.atomic():
            self._conn.execute(
                """
                UPDATE vector_cleanup_jobs
                SET status = 'failed',
                    attempt_count = attempt_count + 1,
                    next_retry_at = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (next_retry, str(error), now, int(job_id)),
            )

    def get_active_document_version_map(self, doc_ids: Sequence[int]) -> dict[int, int]:
        clean_ids = sorted({int(d) for d in doc_ids if d is not None})
        if not clean_ids:
            return {}
        ph = ",".join("?" for _ in clean_ids)
        rows = self._conn.execute(
            f"""
            SELECT dv.doc_id, dv.id AS version_id
            FROM document_versions dv
            JOIN documents d ON d.id = dv.doc_id
            WHERE dv.is_active = 1 AND d.is_deleted = 0 AND dv.doc_id IN ({ph})
            """,
            tuple(clean_ids),
        ).fetchall()
        return {int(r["doc_id"]): int(r["version_id"]) for r in rows}

    # ------------------------------------------------------------------
    # Kişi Listesi Alan Tablosu Kalıcı Görev ve Satır Deposu (008)
    # ------------------------------------------------------------------

    def create_person_field_job(
        self,
        *,
        task_id: str,
        session_id: Optional[str],
        user_request: str,
        requested_field: str = "tc_kimlik_no",
        field_label: str = "T.C. Kimlik No",
        output_format: str = "table",
        total_rows: int = 0,
        status: str = "running",
        payload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        payload_s = json.dumps(payload or {}, ensure_ascii=False)
        with self.atomic():
            self._conn.execute(
                """
                INSERT INTO person_field_table_jobs (
                    task_id, session_id, user_request, requested_field, field_label,
                    output_format, status, current_row_index, total_rows,
                    checked_count, verified_count, payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, 0, 0, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    session_id = COALESCE(excluded.session_id, person_field_table_jobs.session_id),
                    status = excluded.status,
                    total_rows = excluded.total_rows,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    task_id,
                    session_id,
                    user_request,
                    requested_field,
                    field_label,
                    output_format,
                    status,
                    int(total_rows),
                    payload_s,
                    now,
                    now,
                ),
            )
        return self.get_person_field_job(task_id) or {}

    def get_person_field_job(self, task_id: str) -> Optional[dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM person_field_table_jobs WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if not row:
            return None
        d = self._row_dict(row)
        try:
            d["payload"] = json.loads(d.get("payload_json") or "{}")
        except Exception:
            d["payload"] = {}
        return d

    def update_person_field_job(self, task_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        allowed = {
            "session_id",
            "status",
            "current_row_index",
            "total_rows",
            "checked_count",
            "verified_count",
            "clarification_document_id",
            "clarification_question_id",
            "payload_json",
            "payload",
            "error_message",
            "finished_at",
        }
        now = datetime.now(timezone.utc).isoformat()
        updates = ["updated_at = ?"]
        params: list[Any] = [now]
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "payload":
                updates.append("payload_json = ?")
                params.append(json.dumps(v or {}, ensure_ascii=False))
            elif k == "payload_json" and not isinstance(v, str):
                updates.append("payload_json = ?")
                params.append(json.dumps(v or {}, ensure_ascii=False))
            else:
                updates.append(f"{k} = ?")
                params.append(v)
        params.append(task_id)
        with self.atomic():
            self._conn.execute(
                f"UPDATE person_field_table_jobs SET {', '.join(updates)} WHERE task_id = ?",
                tuple(params),
            )
        return self.get_person_field_job(task_id)

    def upsert_person_field_rows(self, task_id: str, rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        with self.atomic():
            for item in rows:
                self._conn.execute(
                    """
                    INSERT INTO person_field_table_rows (
                        task_id, row_index, person_name, assigned_doc_id, date_hint, sgk_hint,
                        raw_row_text, status, field_value, value_source,
                        source_doc_id, source_version_id, source_file_name, doc_type_label,
                        read_scope_json, candidates_json, conflict_details_json,
                        clarification_question_id, error_reason, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(task_id, row_index) DO UPDATE SET
                        person_name = excluded.person_name,
                        assigned_doc_id = excluded.assigned_doc_id,
                        date_hint = excluded.date_hint,
                        sgk_hint = excluded.sgk_hint,
                        raw_row_text = excluded.raw_row_text,
                        updated_at = excluded.updated_at
                    """,
                    (
                        task_id,
                        int(item["row_index"]),
                        str(item.get("person_name") or ""),
                        int(item["assigned_doc_id"]) if item.get("assigned_doc_id") is not None else None,
                        item.get("date_hint"),
                        item.get("sgk_hint"),
                        str(item.get("raw_row_text") or ""),
                        str(item.get("status") or "Kontrol edilmedi"),
                        item.get("field_value"),
                        item.get("value_source"),
                        int(item["source_doc_id"]) if item.get("source_doc_id") is not None else None,
                        int(item["source_version_id"]) if item.get("source_version_id") is not None else None,
                        item.get("source_file_name"),
                        item.get("doc_type_label"),
                        json.dumps(item.get("read_scope") or {}, ensure_ascii=False),
                        json.dumps(item.get("candidates") or [], ensure_ascii=False),
                        json.dumps(item.get("conflict_details") or {}, ensure_ascii=False),
                        item.get("clarification_question_id"),
                        item.get("error_reason"),
                        now,
                    ),
                )
        return self.get_person_field_rows(task_id)

    def get_person_field_rows(self, task_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM person_field_table_rows WHERE task_id = ? ORDER BY row_index",
            (task_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = self._row_dict(r)
            for jcol, key in (
                ("read_scope_json", "read_scope"),
                ("candidates_json", "candidates"),
                ("conflict_details_json", "conflict_details"),
            ):
                try:
                    d[key] = json.loads(d.get(jcol) or ("[]" if key == "candidates" else "{}"))
                except Exception:
                    d[key] = [] if key == "candidates" else {}
            out.append(d)
        return out

    def update_person_field_row(self, task_id: str, row_index: int, **fields: Any) -> Optional[dict[str, Any]]:
        allowed = {
            "person_name",
            "status",
            "field_value",
            "value_source",
            "source_doc_id",
            "source_version_id",
            "source_file_name",
            "doc_type_label",
            "read_scope",
            "read_scope_json",
            "candidates",
            "candidates_json",
            "conflict_details",
            "conflict_details_json",
            "clarification_question_id",
            "error_reason",
        }
        now = datetime.now(timezone.utc).isoformat()
        updates = ["updated_at = ?"]
        params: list[Any] = [now]
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k in {"read_scope", "candidates", "conflict_details"}:
                updates.append(f"{k}_json = ?")
                params.append(json.dumps(v if v is not None else ([] if k == "candidates" else {}), ensure_ascii=False))
            elif k in {"read_scope_json", "candidates_json", "conflict_details_json"} and not isinstance(v, str):
                updates.append(f"{k} = ?")
                params.append(json.dumps(v or {}, ensure_ascii=False))
            else:
                updates.append(f"{k} = ?")
                params.append(v)
        params.extend([task_id, int(row_index)])
        with self.atomic():
            self._conn.execute(
                f"UPDATE person_field_table_rows SET {', '.join(updates)} WHERE task_id = ? AND row_index = ?",
                tuple(params),
            )
        row = self._conn.execute(
            "SELECT * FROM person_field_table_rows WHERE task_id = ? AND row_index = ?",
            (task_id, int(row_index)),
        ).fetchone()
        if not row:
            return None
        d = self._row_dict(row)
        for jcol, key in (
            ("read_scope_json", "read_scope"),
            ("candidates_json", "candidates"),
            ("conflict_details_json", "conflict_details"),
        ):
            try:
                d[key] = json.loads(d.get(jcol) or ("[]" if key == "candidates" else "{}"))
            except Exception:
                d[key] = [] if key == "candidates" else {}
        return d

    def register_close_hook(self, fn: Any) -> None:
        if fn not in self._close_hooks:
            self._close_hooks.append(fn)

    def close(self) -> None:
        self._is_closed = True
        self._vector_store_ref = None
        for fn in list(self._close_hooks):
            try:
                fn()
            except Exception:
                pass
        self._close_hooks.clear()
        self._conn.close()

