"""
Database models and bootstrap.
"""
from __future__ import annotations

import datetime
import hashlib
from typing import Dict, List, Tuple

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    JSON,
    String,
    Text,
    create_engine,
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

from config import DATABASE_URL
from sqlalchemy import event as _sa_event

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})


@_sa_event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_conn, connection_record):
    """Ensure SQLite uses UTF-8 encoding on every connection.

    On Windows the default locale may be GBK/CP936, which can cause
    Chinese text to be garbled when stored or retrieved.
    """
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA encoding = 'UTF-8'")
    cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    filename = Column(String(500), nullable=False)
    file_type = Column(String(20), nullable=False)
    file_path = Column(String(1000), nullable=False)
    file_size = Column(Integer, default=0)
    text_content = Column(Text, default="")
    status = Column(String(20), default="uploaded", index=True)  # uploaded/parsing/extracted/error

    # Versioning metadata.
    doc_group_key = Column(String(80), default="", index=True)
    version_no = Column(Integer, default=1)
    is_current = Column(Boolean, default=True, index=True)
    version_trigger = Column(String(50), default="upload")

    # Content-addressable extraction cache (方案D: 去重复用)
    content_hash = Column(String(40), default="", index=True)
    extraction_cache_key = Column(String(50), default="", index=True)

    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)


class ExtractedData(Base):
    __tablename__ = "extracted_data"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, nullable=False)
    category = Column(String(200), default="")
    field_name = Column(String(500), nullable=False)
    field_value = Column(Text, nullable=False)
    confidence = Column(Float, default=1.0)
    source_text = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class TableFillRecord(Base):
    __tablename__ = "table_fill_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    template_filename = Column(String(500), nullable=False)
    output_filename = Column(String(500), nullable=False)
    output_path = Column(String(1000), nullable=False)
    fill_data = Column(JSON, default={})
    source_doc_ids = Column(Text, default="[]")
    error_stage = Column(String(50), default="")
    error_message = Column(Text, default="")
    coverage_summary = Column(JSON, default={})
    accuracy = Column(Float, default=0.0)
    response_time = Column(Float, default=0.0)
    status = Column(String(20), default="pending", index=True)  # pending/filling/completed/error/processing/cancelled
    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(500), default="新对话")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)


class ChatHistory(Base):
    __tablename__ = "chat_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, default=None)
    role = Column(String(20), nullable=False)  # user/assistant
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class OperationLog(Base):
    __tablename__ = "operation_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_type = Column(String(50), nullable=False)
    document_id = Column(Integer, default=None)
    document_name = Column(String(500), default="")
    detail = Column(Text, default="")
    result_count = Column(Integer, default=0)
    duration = Column(Float, default=0.0)
    status = Column(String(20), default="success")  # success/error/warning
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class OcrStrategyMetric(Base):
    __tablename__ = "ocr_strategy_metrics"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, nullable=False, index=True)
    document_name = Column(String(500), default="")
    file_type = Column(String(20), default="", index=True)
    parsed_type = Column(String(20), default="", index=True)
    extract_profile = Column(String(20), default="balanced", index=True)
    run_source = Column(String(30), default="live", index=True)

    text_length = Column(Integer, default=0)
    native_text_char_count = Column(Integer, default=0)
    embedded_image_count = Column(Integer, default=0)
    ocr_image_count = Column(Integer, default=0)
    preferred_structure_count = Column(Integer, default=0)

    stage2_triggered_count = Column(Integer, default=0)
    stage2_used_count = Column(Integer, default=0)
    rendered_clip_count = Column(Integer, default=0)
    rendered_clip_preferred_count = Column(Integer, default=0)

    parse_duration = Column(Float, default=0.0)
    total_extract_duration = Column(Float, default=0.0)
    avg_ocr_confidence = Column(Float, default=0.0)
    avg_ocr_quality_score = Column(Float, default=0.0)
    avg_structured_table_score = Column(Float, default=0.0)

    full_page_ocr_used = Column(Boolean, default=False, index=True)
    pdf_scan_like = Column(Boolean, default=False, index=True)
    llm_semantic_used = Column(Boolean, default=False, index=True)
    llm_added_count = Column(Integer, default=0)

    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)


class EditorDocument(Base):
    __tablename__ = "editor_documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(500), default="未命名文档")
    source_filename = Column(String(500), default="")
    current_html = Column(Text, default="")
    template_docx_path = Column(String(1000), default="")
    source_format = Column(String(20), default="docx")
    editing_mode = Column(String(20), default="rich")
    source_file_path = Column(String(1000), default="")
    source_text = Column(Text, default="")
    source_metadata = Column(JSON, default={})
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)


class EditorVersion(Base):
    __tablename__ = "editor_versions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    editor_document_id = Column(Integer, nullable=False, index=True)
    version_no = Column(Integer, default=1)
    trigger = Column(String(50), default="manual")
    note = Column(String(500), default="")
    html_content = Column(Text, default="")
    text_content = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class TranslationMemory(Base):
    __tablename__ = "translation_memory"

    id = Column(Integer, primary_key=True, autoincrement=True)
    cache_key = Column(String(64), nullable=False, unique=True, index=True)
    source_lang = Column(String(20), default="zh")
    target_lang = Column(String(20), default="en")
    instruction_variant = Column(String(240), default="")
    model_name = Column(String(120), default="")
    source_text = Column(Text, default="")
    translated_text = Column(Text, default="")
    hit_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)


def _add_column_if_missing(conn, table_name: str, column_name: str, ddl_fragment: str):
    cols = conn.exec_driver_sql(f"PRAGMA table_info({table_name})").fetchall()
    col_names = {c[1] for c in cols}
    if column_name not in col_names:
        conn.exec_driver_sql(f"ALTER TABLE {table_name} ADD COLUMN {ddl_fragment}")


def _group_existing_documents(db) -> Dict[Tuple[str, str], List[Document]]:
    docs = db.query(Document).order_by(Document.created_at.asc(), Document.id.asc()).all()
    grouped: Dict[Tuple[str, str], List[Document]] = {}
    for doc in docs:
        grouped.setdefault((doc.filename or "", doc.file_type or ""), []).append(doc)
    return grouped


def _normalize_existing_document_versions():
    db = SessionLocal()
    try:
        grouped = _group_existing_documents(db)
        changed = False

        for (filename, file_type), items in grouped.items():
            raw = f"{(filename or '').strip().lower()}|{(file_type or '').strip().lower()}"
            group_key = hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:24]

            items.sort(key=lambda x: ((x.created_at or datetime.datetime.min), x.id))
            total = len(items)
            for idx, item in enumerate(items, start=1):
                if not item.doc_group_key:
                    item.doc_group_key = group_key
                    changed = True
                if not item.version_no or item.version_no <= 0:
                    item.version_no = idx
                    changed = True
                if not item.version_trigger:
                    item.version_trigger = "legacy"
                    changed = True
                should_current = idx == total
                if bool(item.is_current) != should_current:
                    item.is_current = should_current
                    changed = True

        if changed:
            db.commit()
    finally:
        db.close()


def init_db():
    Base.metadata.create_all(bind=engine)

    # Lightweight runtime migration for existing SQLite DBs.
    with engine.begin() as conn:
        _add_column_if_missing(conn, "documents", "doc_group_key", "doc_group_key VARCHAR(80) DEFAULT ''")
        _add_column_if_missing(conn, "documents", "version_no", "version_no INTEGER DEFAULT 1")
        _add_column_if_missing(conn, "documents", "is_current", "is_current INTEGER DEFAULT 1")
        _add_column_if_missing(conn, "documents", "version_trigger", "version_trigger VARCHAR(50) DEFAULT 'upload'")
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS idx_documents_group_version ON documents (doc_group_key, version_no)"
        )
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS idx_documents_is_current ON documents (is_current)"
        )
        _add_column_if_missing(conn, "ocr_strategy_metrics", "run_source", "run_source VARCHAR(30) DEFAULT 'live'")
        _add_column_if_missing(
            conn,
            "table_fill_records",
            "source_doc_ids",
            "source_doc_ids TEXT DEFAULT '[]'",
        )
        _add_column_if_missing(
            conn,
            "table_fill_records",
            "error_stage",
            "error_stage VARCHAR(50) DEFAULT ''",
        )
        _add_column_if_missing(
            conn,
            "table_fill_records",
            "error_message",
            "error_message TEXT DEFAULT ''",
        )
        _add_column_if_missing(
            conn,
            "table_fill_records",
            "coverage_summary",
            "coverage_summary JSON DEFAULT '{}'",
        )
        _add_column_if_missing(
            conn,
            "editor_documents",
            "template_docx_path",
            "template_docx_path VARCHAR(1000) DEFAULT ''",
        )
        _add_column_if_missing(
            conn,
            "editor_documents",
            "source_format",
            "source_format VARCHAR(20) DEFAULT 'docx'",
        )
        _add_column_if_missing(
            conn,
            "editor_documents",
            "editing_mode",
            "editing_mode VARCHAR(20) DEFAULT 'rich'",
        )
        _add_column_if_missing(
            conn,
            "editor_documents",
            "source_file_path",
            "source_file_path VARCHAR(1000) DEFAULT ''",
        )
        _add_column_if_missing(
            conn,
            "editor_documents",
            "source_text",
            "source_text TEXT DEFAULT ''",
        )
        _add_column_if_missing(
            conn,
            "editor_documents",
            "source_metadata",
            "source_metadata JSON DEFAULT '{}'",
        )
        _add_column_if_missing(
            conn,
            "documents",
            "content_hash",
            "content_hash VARCHAR(40) DEFAULT ''",
        )
        _add_column_if_missing(
            conn,
            "documents",
            "extraction_cache_key",
            "extraction_cache_key VARCHAR(50) DEFAULT ''",
        )

        # ── FTS5 full-text search index for extracted_data ──
        # Uses external-content trigram tokenizer for Chinese text support.
        # Trigram handles any substring ≥ 3 chars; shorter queries use SQL LIKE.
        # Drop and recreate to ensure tokenizer config is up-to-date.
        conn.exec_driver_sql("DROP TABLE IF EXISTS extracted_data_fts")
        conn.exec_driver_sql("""
            CREATE VIRTUAL TABLE IF NOT EXISTS extracted_data_fts
            USING fts5(
                field_name,
                field_value,
                category,
                content=extracted_data,
                content_rowid=id,
                tokenize='trigram'
            )
        """)

        # Triggers to keep FTS in sync with extracted_data
        conn.exec_driver_sql("""
            CREATE TRIGGER IF NOT EXISTS extracted_data_ai AFTER INSERT ON extracted_data BEGIN
                INSERT INTO extracted_data_fts(rowid, field_name, field_value, category)
                VALUES (new.id, new.field_name, new.field_value, new.category);
            END
        """)
        conn.exec_driver_sql("""
            CREATE TRIGGER IF NOT EXISTS extracted_data_ad AFTER DELETE ON extracted_data BEGIN
                INSERT INTO extracted_data_fts(extracted_data_fts, rowid, field_name, field_value, category)
                VALUES ('delete', old.id, old.field_name, old.field_value, old.category);
            END
        """)
        conn.exec_driver_sql("""
            CREATE TRIGGER IF NOT EXISTS extracted_data_au AFTER UPDATE ON extracted_data BEGIN
                INSERT INTO extracted_data_fts(extracted_data_fts, rowid, field_name, field_value, category)
                VALUES ('delete', old.id, old.field_name, old.field_value, old.category);
                INSERT INTO extracted_data_fts(rowid, field_name, field_value, category)
                VALUES (new.id, new.field_name, new.field_value, new.category);
            END
        """)

    _normalize_existing_document_versions()
    ensure_fts5_populated()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def rebuild_fts5_index():
    """Rebuild the FTS5 index from existing extracted_data rows.

    Call this once after upgrading to populate the index for the first time,
    or whenever the index becomes stale.  Safe to call repeatedly.
    """
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO extracted_data_fts(extracted_data_fts) VALUES ('rebuild')"
        )


def ensure_fts5_populated():
    """Auto-populate FTS5 index if it exists but is empty while extracted_data has rows."""
    try:
        with engine.connect() as conn:
            fts_count = conn.exec_driver_sql(
                "SELECT COUNT(*) FROM extracted_data_fts"
            ).scalar()
            data_count = conn.exec_driver_sql(
                "SELECT COUNT(*) FROM extracted_data"
            ).scalar()
            if data_count > 0 and fts_count == 0:
                rebuild_fts5_index()
    except Exception:
        pass  # FTS5 table may not exist yet on first run
