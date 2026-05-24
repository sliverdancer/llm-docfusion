"""
Version helpers for uploaded documents and DocEditor content.
"""
from __future__ import annotations

import datetime
import hashlib
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from config import UPLOAD_DIR
from database import Document, EditorDocument, EditorVersion, ExtractedData

MAX_UPLOAD_VERSIONS = 20
MAX_EDITOR_VERSIONS = 20


def normalize_text_from_html(html_content: str) -> str:
    if not html_content:
        return ""
    text = re.sub(r"<[^>]+>", " ", html_content)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def compute_doc_group_key(filename: str, file_type: str) -> str:
    raw = f"{(filename or '').strip().lower()}|{(file_type or '').strip().lower()}"
    return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:24]


def build_unique_upload_path(filename: str) -> str:
    safe_name = Path(filename or "document").name
    unique_prefix = datetime.datetime.utcnow().strftime("%Y%m%d%H%M%S") + "_" + uuid.uuid4().hex[:8]
    return str(UPLOAD_DIR / f"{unique_prefix}_{safe_name}")


def _find_chain_head(db: Session, filename: str, file_type: str) -> Optional[Document]:
    return (
        db.query(Document)
        .filter(
            Document.filename == filename,
            Document.file_type == file_type,
        )
        .order_by(Document.version_no.desc(), Document.id.desc())
        .first()
    )


def _next_chain_version_no(db: Session, group_key: str) -> int:
    docs = (
        db.query(Document)
        .filter(Document.doc_group_key == group_key)
        .order_by(Document.version_no.desc(), Document.id.desc())
        .limit(1)
        .all()
    )
    if not docs:
        return 1
    return int(docs[0].version_no or 0) + 1


def create_document_version_record(
    db: Session,
    *,
    filename: str,
    file_type: str,
    file_path: str,
    file_size: int,
    status: str = "uploaded",
    trigger: str = "upload",
) -> Document:
    head = _find_chain_head(db, filename, file_type)
    group_key = head.doc_group_key if head and head.doc_group_key else compute_doc_group_key(filename, file_type)
    version_no = _next_chain_version_no(db, group_key)

    db.query(Document).filter(Document.doc_group_key == group_key, Document.is_current == True).update(  # noqa: E712
        {"is_current": False}
    )

    doc = Document(
        filename=filename,
        file_type=file_type,
        file_path=file_path,
        file_size=file_size,
        status=status,
        doc_group_key=group_key,
        version_no=version_no,
        is_current=True,
        version_trigger=trigger,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def get_document_chain(db: Session, doc_id: int) -> Tuple[Optional[Document], List[Document]]:
    base = db.query(Document).filter(Document.id == doc_id).first()
    if not base:
        return None, []
    if base.doc_group_key:
        versions = (
            db.query(Document)
            .filter(Document.doc_group_key == base.doc_group_key)
            .order_by(Document.version_no.desc(), Document.id.desc())
            .all()
        )
    else:
        versions = [base]
    current = next((d for d in versions if bool(d.is_current)), versions[0] if versions else base)
    return current, versions


def _safe_delete_file_if_unreferenced(db: Session, file_path: str, excluding_doc_id: int):
    if not file_path:
        return
    exists_elsewhere = (
        db.query(Document)
        .filter(Document.file_path == file_path, Document.id != excluding_doc_id)
        .count()
    )
    if exists_elsewhere == 0 and os.path.exists(file_path):
        try:
            os.remove(file_path)
        except OSError:
            pass


def delete_document_record(db: Session, doc: Document):
    db.query(ExtractedData).filter(ExtractedData.document_id == doc.id).delete()
    _safe_delete_file_if_unreferenced(db, doc.file_path, doc.id)
    db.delete(doc)


def prune_document_versions(db: Session, group_key: str, keep_count: int = MAX_UPLOAD_VERSIONS):
    versions = (
        db.query(Document)
        .filter(Document.doc_group_key == group_key)
        .order_by(Document.version_no.desc(), Document.id.desc())
        .all()
    )
    if len(versions) <= keep_count:
        return
    to_remove = versions[keep_count:]
    for old in to_remove:
        delete_document_record(db, old)
    db.commit()


def rollback_document_to_version(db: Session, current_doc: Document, target_doc: Document) -> Document:
    if not current_doc.doc_group_key or current_doc.doc_group_key != target_doc.doc_group_key:
        raise ValueError("version mismatch")
    if not target_doc.file_path or not os.path.exists(target_doc.file_path):
        raise ValueError("target version file missing")

    new_path = build_unique_upload_path(target_doc.filename)
    shutil.copy2(target_doc.file_path, new_path)

    new_doc = create_document_version_record(
        db,
        filename=target_doc.filename,
        file_type=target_doc.file_type,
        file_path=new_path,
        file_size=os.path.getsize(new_path),
        status="uploaded",
        trigger="rollback",
    )
    return new_doc


def create_editor_document(
    db: Session,
    *,
    title: str = "",
    source_filename: str = "",
    html_content: str = "",
    source_format: str = "docx",
    editing_mode: str = "rich",
    source_file_path: str = "",
    source_text: str = "",
    source_metadata: dict | None = None,
    create_initial_version: bool = False,
    trigger: str = "manual",
    note: str = "",
) -> EditorDocument:
    editor_doc = EditorDocument(
        title=title.strip() or source_filename.strip() or "未命名文档",
        source_filename=source_filename.strip(),
        current_html=html_content or "",
        source_format=(source_format or "docx").strip().lower(),
        editing_mode=(editing_mode or "rich").strip().lower(),
        source_file_path=source_file_path.strip(),
        source_text=source_text or "",
        source_metadata=dict(source_metadata or {}),
    )
    db.add(editor_doc)
    db.commit()
    db.refresh(editor_doc)

    if create_initial_version:
        add_editor_version(
            db,
            editor_document=editor_doc,
            html_content=html_content or "",
            trigger=trigger,
            note=note,
        )
    return editor_doc


def add_editor_version(
    db: Session,
    *,
    editor_document: EditorDocument,
    html_content: str,
    trigger: str = "manual",
    note: str = "",
) -> EditorVersion:
    last = (
        db.query(EditorVersion)
        .filter(EditorVersion.editor_document_id == editor_document.id)
        .order_by(EditorVersion.version_no.desc(), EditorVersion.id.desc())
        .first()
    )
    next_no = (last.version_no if last else 0) + 1

    editor_document.current_html = html_content or ""
    if note and not editor_document.title:
        editor_document.title = note[:100]

    version = EditorVersion(
        editor_document_id=editor_document.id,
        version_no=next_no,
        trigger=trigger or "manual",
        note=(note or "")[:500],
        html_content=html_content or "",
        text_content=normalize_text_from_html(html_content or ""),
    )
    db.add(version)
    db.commit()
    db.refresh(version)

    prune_editor_versions(db, editor_document.id, keep_count=MAX_EDITOR_VERSIONS)
    db.refresh(editor_document)
    return version


def prune_editor_versions(db: Session, editor_document_id: int, keep_count: int = MAX_EDITOR_VERSIONS):
    versions = (
        db.query(EditorVersion)
        .filter(EditorVersion.editor_document_id == editor_document_id)
        .order_by(EditorVersion.version_no.desc(), EditorVersion.id.desc())
        .all()
    )
    if len(versions) <= keep_count:
        return
    for old in versions[keep_count:]:
        db.delete(old)
    db.commit()

