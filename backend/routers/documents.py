"""
Document management and version APIs.
"""
from __future__ import annotations

import asyncio
import difflib
import os
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from config import SUPPORTED_DOC_TYPES
from database import Document, ExtractedData, OperationLog, SessionLocal, get_db
from services.extraction_service import extraction_progress, extraction_service
from services.ocr_metrics_service import get_ocr_strategy_summary
from services.table_fill_service import _recover_stale_processing_states
from services.version_service import (
    build_unique_upload_path,
    create_document_version_record,
    delete_document_record,
    get_document_chain,
    prune_document_versions,
    rollback_document_to_version,
)

router = APIRouter(prefix="/api/documents", tags=["documents"])


def _run_extraction_in_thread(doc_id: int, extract_profile: str = "balanced"):
    db = SessionLocal()
    try:
        return extraction_service.extract_document(db, doc_id, extract_profile=extract_profile)
    finally:
        db.close()


def _run_extract_all_in_thread(extract_profile: str = "balanced"):
    db = SessionLocal()
    try:
        return extraction_service.extract_all_documents(db, extract_profile=extract_profile)
    finally:
        db.close()


def _serialize_doc(d: Document, version_count: int = 1, text_preview: Optional[str] = None):
    preview = (
        text_preview
        if text_preview is not None
        else ((d.text_content[:200] + "...") if d.text_content and len(d.text_content) > 200 else (d.text_content or ""))
    )
    return {
        "id": d.id,
        "filename": d.filename,
        "file_type": d.file_type,
        "file_size": d.file_size,
        "status": d.status,
        "created_at": d.created_at.isoformat() if d.created_at else "",
        "text_preview": preview,
        "doc_group_key": d.doc_group_key or "",
        "version_no": int(d.version_no or 1),
        "version_count": int(version_count or 1),
    }


def _ensure_same_chain(doc_a: Document, doc_b: Document):
    if not doc_a or not doc_b:
        raise HTTPException(status_code=404, detail="document not found")
    if (doc_a.doc_group_key or "") != (doc_b.doc_group_key or ""):
        raise HTTPException(status_code=400, detail="versions are not in same chain")


def _build_text_diff(from_text: str, to_text: str, from_label: str, to_label: str) -> str:
    from_lines = (from_text or "").splitlines()
    to_lines = (to_text or "").splitlines()
    diff_lines = list(
        difflib.unified_diff(
            from_lines,
            to_lines,
            fromfile=from_label,
            tofile=to_label,
            lineterm="",
            n=2,
        )
    )
    return "\n".join(diff_lines)


@router.post("/upload")
async def upload_documents(
    files: List[UploadFile] = File(...),
    extract_profile: str = Query("balanced", pattern="^(fast|balanced|accurate)$"),
    db: Session = Depends(get_db),
):
    uploaded = []
    errors = []

    for file in files:
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in SUPPORTED_DOC_TYPES:
            errors.append({"filename": file.filename, "error": f"unsupported file type: {ext}"})
            continue

        try:
            content = await file.read()
            file_path = build_unique_upload_path(file.filename)
            with open(file_path, "wb") as f:
                f.write(content)

            doc = create_document_version_record(
                db,
                filename=file.filename,
                file_type=ext.lstrip("."),
                file_path=file_path,
                file_size=len(content),
                status="uploaded",
                trigger="upload",
            )

            try:
                await asyncio.to_thread(_run_extraction_in_thread, doc.id, extract_profile)
            except Exception:
                # Keep upload successful even when extraction fails.
                pass

            db.refresh(doc)
            prune_document_versions(db, doc.doc_group_key)
            uploaded.append(_serialize_doc(doc))
        except Exception as e:
            errors.append({"filename": file.filename, "error": str(e)})

    return {
        "success": True,
        "uploaded": uploaded,
        "errors": errors,
        "message": f"uploaded {len(uploaded)} file(s)" + (f", failed {len(errors)} file(s)" if errors else ""),
    }


@router.get("")
async def list_documents(db: Session = Depends(get_db)):
    _recover_stale_processing_states(db)
    docs = (
        db.query(
            Document.id,
            Document.filename,
            Document.file_type,
            Document.file_size,
            Document.status,
            Document.created_at,
            Document.doc_group_key,
            Document.version_no,
        )
        .filter(Document.is_current == True)  # noqa: E712
        .order_by(Document.created_at.desc(), Document.id.desc())
        .all()
    )
    chain_counts = dict(
        db.query(Document.doc_group_key, func.count(Document.id))
        .group_by(Document.doc_group_key)
        .all()
    )
    return {
        "success": True,
        "data": [
            {
                "id": d.id,
                "filename": d.filename,
                "file_type": d.file_type,
                "file_size": d.file_size,
                "status": d.status,
                "created_at": d.created_at.isoformat() if d.created_at else "",
                "text_preview": "",
                "doc_group_key": d.doc_group_key or "",
                "version_no": int(d.version_no or 1),
                "version_count": int(chain_counts.get(d.doc_group_key, 1) or 1),
            }
            for d in docs
        ],
    }


@router.get("/extraction-progress")
async def get_extraction_progress():
    return {"success": True, "data": extraction_progress}


@router.get("/accuracy-stats")
async def get_accuracy_stats(db: Session = Depends(get_db)):
    base_query = (
        db.query(ExtractedData)
        .join(Document, ExtractedData.document_id == Document.id)
        .filter(Document.is_current == True)  # noqa: E712
    )

    total = base_query.count()
    avg_conf = db.query(func.avg(ExtractedData.confidence)).join(
        Document, ExtractedData.document_id == Document.id
    ).filter(Document.is_current == True).scalar() or 0.0  # noqa: E712

    high = base_query.filter(ExtractedData.confidence >= 0.9).count()
    medium = base_query.filter(ExtractedData.confidence >= 0.6, ExtractedData.confidence < 0.9).count()
    low = base_query.filter(ExtractedData.confidence < 0.6).count()

    doc_stats = (
        db.query(
            ExtractedData.document_id,
            func.count(ExtractedData.id).label("count"),
            func.avg(ExtractedData.confidence).label("avg_conf"),
        )
        .join(Document, ExtractedData.document_id == Document.id)
        .filter(Document.is_current == True)  # noqa: E712
        .group_by(ExtractedData.document_id)
        .all()
    )
    doc_ids = [r[0] for r in doc_stats]
    docs = db.query(Document).filter(Document.id.in_(doc_ids)).all() if doc_ids else []
    doc_map = {d.id: d.filename for d in docs}
    per_doc = [
        {
            "document_id": r[0],
            "filename": doc_map.get(r[0], f"#{r[0]}"),
            "count": r[1],
            "avg_confidence": round(float(r[2] or 0), 3),
        }
        for r in doc_stats
    ]
    per_doc.sort(key=lambda x: x["avg_confidence"])

    return {
        "success": True,
        "data": {
            "total": total,
            "avg_confidence": round(float(avg_conf), 3),
            "distribution": {"high": high, "medium": medium, "low": low},
            "per_document": per_doc[:20],
        },
    }


@router.get("/operation-logs")
async def get_operation_logs(limit: int = 100, db: Session = Depends(get_db)):
    logs = db.query(OperationLog).order_by(OperationLog.id.desc()).limit(limit).all()
    return {
        "success": True,
        "data": [
            {
                "id": log.id,
                "event_type": log.event_type,
                "document_name": log.document_name,
                "detail": log.detail,
                "result_count": log.result_count,
                "duration": log.duration,
                "status": log.status,
                "created_at": log.created_at.strftime("%Y-%m-%d %H:%M:%S") if log.created_at else "",
            }
            for log in logs
        ],
    }


@router.get("/ocr-strategy-stats")
async def get_ocr_strategy_stats(
    days: int = Query(30, ge=1, le=365),
    limit: int = Query(500, ge=1, le=5000),
    db: Session = Depends(get_db),
):
    return {
        "success": True,
        "data": get_ocr_strategy_summary(db, days=days, limit=limit),
    }


@router.get("/extracted-data/summary")
async def get_extracted_data_summary(db: Session = Depends(get_db)):
    results = (
        db.query(ExtractedData.document_id, func.count(ExtractedData.id).label("count"))
        .join(Document, ExtractedData.document_id == Document.id)
        .filter(Document.is_current == True)  # noqa: E712
        .group_by(ExtractedData.document_id)
        .all()
    )
    doc_ids = [r[0] for r in results]
    docs = db.query(Document).filter(Document.id.in_(doc_ids)).all() if doc_ids else []
    doc_map = {d.id: d for d in docs}

    summary = [
        {
            "document_id": doc_id,
            "filename": doc_map.get(doc_id).filename if doc_map.get(doc_id) else f"document#{doc_id}",
            "file_type": doc_map.get(doc_id).file_type if doc_map.get(doc_id) else "",
            "count": count,
        }
        for doc_id, count in results
    ]
    summary.sort(key=lambda x: x["count"], reverse=True)
    return {"success": True, "data": summary, "total": sum(r[1] for r in results)}


@router.get("/extracted-data/all")
async def get_all_extracted_data(
    page: int = 1,
    page_size: int = 50,
    document_id: int = None,
    keyword: str = None,
    db: Session = Depends(get_db),
):
    query = (
        db.query(ExtractedData, Document.filename)
        .join(Document, ExtractedData.document_id == Document.id)
        .filter(Document.is_current == True)  # noqa: E712
    )
    if document_id:
        query = query.filter(ExtractedData.document_id == document_id)
        page_size = min(page_size, 2000)
    if keyword:
        query = query.filter(
            ExtractedData.field_name.contains(keyword)
            | ExtractedData.field_value.contains(keyword)
            | ExtractedData.category.contains(keyword)
        )

    total = query.count()
    rows = query.order_by(ExtractedData.id).offset((page - 1) * page_size).limit(page_size).all()
    data = [
        {
            "id": ed.id,
            "document_id": ed.document_id,
            "document_name": doc_name or "",
            "category": ed.category,
            "field_name": ed.field_name,
            "field_value": ed.field_value,
            "confidence": ed.confidence,
            "source_text": ed.source_text,
        }
        for ed, doc_name in rows
    ]
    return {
        "success": True,
        "data": data,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
    }


@router.get("/{doc_id}")
async def get_document(doc_id: int, db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="document not found")

    extracted = db.query(ExtractedData).filter(ExtractedData.document_id == doc_id).all()
    _, versions = get_document_chain(db, doc_id)
    return {
        "success": True,
        "data": {
            "id": doc.id,
            "filename": doc.filename,
            "file_type": doc.file_type,
            "file_size": doc.file_size,
            "text_content": doc.text_content or "",
            "status": doc.status,
            "created_at": doc.created_at.isoformat() if doc.created_at else "",
            "version_no": int(doc.version_no or 1),
            "version_count": len(versions),
            "is_current": bool(doc.is_current),
            "extracted_data": [
                {
                    "id": ed.id,
                    "category": ed.category,
                    "field_name": ed.field_name,
                    "field_value": ed.field_value,
                    "confidence": ed.confidence,
                    "source_text": ed.source_text,
                }
                for ed in extracted
            ],
        },
    }


@router.get("/{doc_id}/versions")
async def list_document_versions(doc_id: int, db: Session = Depends(get_db)):
    current, versions = get_document_chain(db, doc_id)
    if not current:
        raise HTTPException(status_code=404, detail="document not found")
    return {
        "success": True,
        "data": [
            {
                "id": d.id,
                "version_no": int(d.version_no or 1),
                "is_current": bool(d.is_current),
                "status": d.status,
                "file_size": d.file_size,
                "trigger": d.version_trigger or "",
                "created_at": d.created_at.isoformat() if d.created_at else "",
            }
            for d in versions
        ],
    }


@router.get("/{doc_id}/versions/diff")
async def get_document_version_diff(
    doc_id: int,
    from_id: int = Query(...),
    to_id: int = Query(...),
    db: Session = Depends(get_db),
):
    current, versions = get_document_chain(db, doc_id)
    if not current:
        raise HTTPException(status_code=404, detail="document not found")

    version_map = {v.id: v for v in versions}
    from_doc = version_map.get(from_id)
    to_doc = version_map.get(to_id)
    if not from_doc or not to_doc:
        raise HTTPException(status_code=404, detail="version not found in chain")

    diff_text = _build_text_diff(
        from_doc.text_content or "",
        to_doc.text_content or "",
        f"v{from_doc.version_no}",
        f"v{to_doc.version_no}",
    )
    return {
        "success": True,
        "data": {
            "from_id": from_doc.id,
            "to_id": to_doc.id,
            "from_version_no": int(from_doc.version_no or 1),
            "to_version_no": int(to_doc.version_no or 1),
            "diff": diff_text,
        },
    }


@router.post("/{doc_id}/versions/{version_id}/rollback")
async def rollback_document_version(doc_id: int, version_id: int, db: Session = Depends(get_db)):
    current, versions = get_document_chain(db, doc_id)
    if not current:
        raise HTTPException(status_code=404, detail="document not found")

    target = next((v for v in versions if v.id == version_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="version not found")
    _ensure_same_chain(current, target)

    try:
        new_doc = rollback_document_to_version(db, current, target)
        await asyncio.to_thread(_run_extraction_in_thread, new_doc.id, "balanced")
        db.refresh(new_doc)
        prune_document_versions(db, new_doc.doc_group_key)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"rollback failed: {e}")

    return {
        "success": True,
        "message": f"rolled back to v{int(target.version_no or 1)} and created new head",
        "data": _serialize_doc(new_doc),
    }


@router.delete("/{doc_id}")
async def delete_document(
    doc_id: int,
    mode: str = Query("all", pattern="^(current|all)$"),
    db: Session = Depends(get_db),
):
    current, versions = get_document_chain(db, doc_id)
    if not current:
        raise HTTPException(status_code=404, detail="document not found")

    if mode == "all":
        for item in versions:
            delete_document_record(db, item)
        db.commit()
        return {"success": True, "message": f"deleted {len(versions)} version(s)"}

    # mode=current
    to_delete = current
    remaining = [v for v in versions if v.id != to_delete.id]
    delete_document_record(db, to_delete)

    if remaining:
        next_current = sorted(
            remaining,
            key=lambda x: (int(x.version_no or 0), x.id),
            reverse=True,
        )[0]
        next_current.is_current = True
    db.commit()

    return {
        "success": True,
        "message": "deleted current version" + (", chain still exists" if remaining else ", chain removed"),
    }


@router.post("/{doc_id}/extract")
async def extract_document(
    doc_id: int,
    extract_profile: str = Query("balanced", pattern="^(fast|balanced|accurate)$"),
    db: Session = Depends(get_db),
):
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="document not found")
    try:
        result = await asyncio.to_thread(_run_extraction_in_thread, doc_id, extract_profile)
        return {
            "success": True,
            "message": f"extraction completed: {len(result)} item(s)",
            "status": "extracted",
            "data_count": len(result),
            "extract_profile": extract_profile,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"extract failed: {str(e)}")


@router.post("/extract-all")
async def extract_all_documents(
    extract_profile: str = Query("balanced", pattern="^(fast|balanced|accurate)$"),
    db: Session = Depends(get_db),
):
    docs = (
        db.query(Document)
        .filter(Document.is_current == True, Document.status.in_(["uploaded", "error"]))  # noqa: E712
        .all()
    )
    if not docs:
        return {"success": True, "message": "no documents to extract", "data": {"success": [], "failed": []}}

    results = await asyncio.to_thread(_run_extract_all_in_thread, extract_profile)
    return {
        "success": True,
        "message": f"done: {len(results['success'])} success, {len(results['failed'])} failed",
        "data": results,
        "extract_profile": extract_profile,
    }
