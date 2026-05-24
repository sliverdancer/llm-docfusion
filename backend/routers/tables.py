"""
Table fill API routes.
"""
import asyncio
import hashlib
import json
import logging
import os
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session
from sse_starlette.sse import EventSourceResponse

from config import OUTPUT_DIR, SUPPORTED_DOC_TYPES, SUPPORTED_TEMPLATE_TYPES, UPLOAD_DIR
from database import Document, ExtractedData, SessionLocal, TableFillRecord, get_db
from parsers import get_parser
from services.constraint_service import constraint_service, parse_constraint_payload
from services.extraction_service import extraction_service
from services.fill_target_service import build_template_fill_target_model
from services.fill_plan_service import attach_execution_plans, build_context_signature, validate_execution_plan
from services.table_fill_service import _extract_tables_from_parsed, _recover_stale_processing_states, table_fill_service
from services.version_service import build_unique_upload_path, create_document_version_record, prune_document_versions

_logger = logging.getLogger(__name__)

# ── Global task management ────────────────────────────────────
# Thread pool limits max concurrent fill tasks to avoid resource exhaustion.
_fill_thread_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="fill")
# Cancel events keyed by fill record id.
_active_fill_cancel_events: Dict[int, threading.Event] = {}
# SSE subscriber queues keyed by a simple counter; each SSE client gets one.
_sse_subscribers: Dict[int, asyncio.Queue] = {}
_sse_subscriber_counter = 0
_sse_lock = threading.Lock()
# Cache the main event loop reference for thread-safe SSE broadcasting.
_main_event_loop: Optional[asyncio.AbstractEventLoop] = None


def _set_main_event_loop():
    """Capture the main asyncio event loop (call once at startup)."""
    global _main_event_loop
    try:
        _main_event_loop = asyncio.get_running_loop()
    except RuntimeError:
        pass


def _broadcast_sse_event(event_type: str, data: dict):
    """Push a fill status event to all SSE subscribers (thread-safe).

    Uses loop.call_soon_threadsafe when called from a background thread
    to safely enqueue into asyncio.Queue objects.
    """
    payload = json.dumps(data, ensure_ascii=False, default=str)
    msg = {"event": event_type, "data": payload}
    with _sse_lock:
        dead_keys = []
        for key, queue in list(_sse_subscribers.items()):
            try:
                if _main_event_loop and _main_event_loop.is_running():
                    _main_event_loop.call_soon_threadsafe(queue.put_nowait, msg)
                else:
                    queue.put_nowait(msg)
            except (asyncio.QueueFull, RuntimeError):
                dead_keys.append(key)
        for key in dead_keys:
            _sse_subscribers.pop(key, None)

router = APIRouter(prefix="/api/tables", tags=["表格填写"])


class FillRecordRenameRequest(BaseModel):
    output_filename: str


def _extract_text_preview_from_parsed(parsed: Dict[str, Any]) -> str:
    return str(
        parsed.get("full_text")
        or parsed.get("text_content")
        or parsed.get("content")
        or ""
    ).strip()[:4000]


def _build_source_preview_context(filename: str, file_type: str, parsed: Dict[str, Any]) -> Dict[str, Any]:
    preview_tables = []
    for table in _extract_tables_from_parsed(parsed):
        rows = list(table.get("rows", []) or [])
        preview_tables.append(
            {
                "headers": list(table.get("headers", []) or []),
                "rows": rows[:800],
                "row_count": len(rows),
            }
        )
    return {
        "filename": filename,
        "file_type": file_type,
        "text_preview": _extract_text_preview_from_parsed(parsed),
        "tables": preview_tables,
    }


def _build_source_preview_context_from_payload(filename: str, content: bytes) -> Dict[str, Any]:
    temp_path = build_unique_upload_path(filename)
    try:
        with open(temp_path, "wb") as f:
            f.write(content)
        parser = get_parser(temp_path)
        try:
            parsed = parser.parse(temp_path, profile="balanced")
        except TypeError:
            parsed = parser.parse(temp_path)
        return _build_source_preview_context(filename, Path(filename).suffix.lower().lstrip("."), parsed or {})
    finally:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass


def _build_source_preview_context_from_doc(doc: Document) -> Dict[str, Any]:
    parsed: Dict[str, Any] = {}
    if doc.file_path and os.path.exists(doc.file_path):
        try:
            parser = get_parser(doc.file_path)
            try:
                parsed = parser.parse(doc.file_path, profile="balanced")
            except TypeError:
                parsed = parser.parse(doc.file_path)
        except Exception:
            parsed = {}
    if not parsed and doc.text_content:
        parsed = {"text_content": doc.text_content}
    return _build_source_preview_context(doc.filename, doc.file_type, parsed)


def _normalize_fill_strategy(fill_strategy: Optional[str]) -> str:
    value = str(fill_strategy or "auto").strip().lower()
    return value if value in {"auto", "latest_snapshot", "detail_first", "partial_fill"} else "auto"


def _normalize_header_match_mode(header_match_mode: Optional[str]) -> str:
    value = str(header_match_mode or "expanded").strip().lower()
    return value if value in {"normal", "expanded"} else "expanded"


def _normalize_merge_policy(merge_policy: Optional[str]) -> str:
    value = str(merge_policy or "auto").strip().lower()
    return value if value in {"auto", "latest_snapshot", "detail_first", "combine_all_matching"} else "auto"


def _build_plan_context_signature(
    template_filename: str,
    template_content: bytes,
    source_payloads: Optional[List[Dict[str, Any]]] = None,
    selected_doc_ids: Optional[List[int]] = None,
    constraint_text: Optional[str] = None,
    constraint_file: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    constraint_payload = parse_constraint_payload(constraint_text, constraint_file)
    return build_context_signature(
        template_filename=template_filename,
        template_content=template_content,
        source_payloads=source_payloads,
        doc_ids=selected_doc_ids,
        raw_constraint_text=str(constraint_payload.get("raw_text", "") or ""),
        constraint_file=constraint_file,
    )


def _parse_execution_plan_payload(execution_plan: Optional[str]) -> Optional[Dict[str, Any]]:
    raw = str(execution_plan or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"执行计划格式无效: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="执行计划格式无效，请重新选择填写方式。")
    return parsed


def _apply_execution_plan_to_constraints(
    constraint_result: Optional[Dict[str, Any]],
    execution_plan: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not execution_plan:
        return constraint_result

    plan = dict(execution_plan)
    action = str(plan.get("action", "") or "execute").strip().lower()
    if action == "cancel":
        raise HTTPException(status_code=400, detail="已取消本次填写，请重新选择填写方式。")

    result = dict(constraint_result or {})
    execution = dict(plan.get("execution", {}) or {})
    intent = dict(plan.get("constraint_intent", {}) or {})
    parsed = dict(result.get("parsed", {}) or {})

    if intent.get("active"):
        row_filter = dict(intent.get("row_filter", {}) or {})
        if row_filter:
            parsed["row_filter"] = row_filter
        if row_filter.get("date_range"):
            parsed["date_range"] = dict(row_filter.get("date_range") or {})
        if row_filter.get("entity_scope"):
            parsed["entity_scope"] = dict(row_filter.get("entity_scope") or {})
        parsed["preserve_matches"] = str(intent.get("preserve_matches", "") or parsed.get("preserve_matches", "auto") or "auto")
        parsed["required_dimensions"] = list(intent.get("required_dimensions", []) or parsed.get("required_dimensions", []) or [])
        parsed["source_preference"] = list(intent.get("source_preference", []) or parsed.get("source_preference", []) or parsed.get("source_priority", []) or [])
        if parsed.get("source_preference") and not parsed.get("source_priority"):
            parsed["source_priority"] = list(parsed["source_preference"])
        result["active"] = True

    parsed["merge_policy"] = str(execution.get("merge_policy", "") or parsed.get("merge_policy", "auto") or "auto")
    result["parsed"] = parsed
    return result


def _run_fill_in_thread(
    template_path: str,
    template_filename: str,
    selected_doc_ids,
    fill_strategy: str = "auto",
    header_match_mode: str = "expanded",
    constraint_result: Optional[Dict[str, Any]] = None,
):
    db = SessionLocal()
    try:
        return table_fill_service.fill_template(
            db,
            template_path,
            template_filename,
            selected_doc_ids,
            fill_strategy=fill_strategy,
            header_match_mode=header_match_mode,
            constraint_result=constraint_result,
        )
    finally:
        db.close()


def _build_uploaded_template_path(filename: str) -> str:
    suffix = Path(str(filename or "")).suffix or ".xlsx"
    return str(UPLOAD_DIR / f"template_{time.time_ns()}_{uuid4().hex[:8]}{suffix}")


def _parse_doc_ids(doc_ids: Optional[str]) -> Optional[List[int]]:
    if not doc_ids:
        return None
    try:
        parsed = json.loads(doc_ids)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, list):
        return None

    normalized: List[int] = []
    for item in parsed:
        try:
            normalized.append(int(item))
        except (TypeError, ValueError):
            continue
    return normalized or None


def _parse_json_list_or_empty(raw_value: Any) -> List[Any]:
    if isinstance(raw_value, list):
        return raw_value
    try:
        parsed = json.loads(str(raw_value or "[]"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _collect_template_target_fields(template_structure: Dict[str, Any]) -> List[str]:
    model = build_template_fill_target_model(template_structure)
    fields = list(model.get("core_fields", []) or [])
    if fields:
        return fields

    sheets = template_structure.get("sheets", []) or template_structure.get("tables", []) or []
    fallback_fields: List[str] = []
    seen = set()
    for sheet in sheets:
        for header in sheet.get("headers", []) or []:
            name = str(header.get("name", "") if isinstance(header, dict) else header or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            fallback_fields.append(name)
    return fallback_fields


def _sanitize_output_filename(filename: str, fallback_filename: str) -> str:
    fallback_name = Path(str(fallback_filename or "filled.xlsx")).name or "filled.xlsx"
    fallback_suffix = Path(fallback_name).suffix or ".xlsx"
    requested_name = str(filename or "").strip()

    if not requested_name:
        raise ValueError("output filename is empty")

    requested_path = Path(requested_name)
    requested_suffix = requested_path.suffix or fallback_suffix
    requested_stem = requested_path.stem if requested_path.suffix else requested_name
    safe_stem = "".join("_" if ch in '<>:"/\\|?*' else ch for ch in requested_stem).strip().strip(".")
    safe_stem = " ".join(safe_stem.split())

    if not safe_stem:
        raise ValueError("output filename is invalid")

    return f"{safe_stem[:180]}{requested_suffix}"


def _serialize_doc(db: Session, doc: Document) -> Dict[str, Any]:
    version_count = (
        db.query(func.count(Document.id))
        .filter(Document.doc_group_key == doc.doc_group_key)
        .scalar()
        or 1
    )
    return {
        "id": doc.id,
        "filename": doc.filename,
        "file_type": doc.file_type,
        "file_size": doc.file_size,
        "status": doc.status,
        "created_at": doc.created_at.isoformat() if doc.created_at else "",
        "text_preview": (doc.text_content[:200] + "...") if doc.text_content and len(doc.text_content) > 200 else (doc.text_content or ""),
        "doc_group_key": doc.doc_group_key or "",
        "version_no": int(doc.version_no or 1),
        "version_count": int(version_count or 1),
    }


def _run_upload_documents_and_fill_in_thread(
    template_path: str,
    template_filename: str,
    source_payloads: List[Dict[str, Any]],
    extract_profile: str,
    fill_strategy: str,
    header_match_mode: str,
    constraint_text: Optional[str] = None,
    constraint_file: Optional[Dict[str, Any]] = None,
    merge_policy: str = "auto",
) -> Dict[str, Any]:
    db = SessionLocal()
    persisted_paths: List[str] = []
    wall_start = time.time()
    try:
        parser = get_parser(template_path)
        template_structure = parser.get_template_structure(template_path)
        target_model = build_template_fill_target_model(template_structure)
        target_fields = list(target_model.get("core_fields", []) or _collect_template_target_fields(template_structure))
        template_context = {
            "template_filename": template_filename,
            "target_fields": target_fields,
            "target_model": target_model,
        }
        source_contexts = [
            _build_source_preview_context_from_payload(
                str(payload["filename"]),
                payload["content"],
            )
            for payload in source_payloads
        ]
        constraint_result = constraint_service.analyze_constraints(
            template_filename,
            template_structure,
            source_contexts,
            constraint_text=constraint_text,
            constraint_file=constraint_file,
        )
        if constraint_result.get("active") and merge_policy != "auto":
            constraint_result.setdefault("parsed", {})["merge_policy"] = merge_policy

        uploaded_docs: List[Document] = []
        cache_hit_doc_ids: List[int] = []  # 方案D: 命中缓存的 doc_id
        docs_needing_extraction: List[Document] = []
        for payload in source_payloads:
            filename = str(payload["filename"])
            content = payload["content"]
            ext = Path(filename).suffix.lower()

            # 方案D: 复合 hash 去重
            content_hash = hashlib.md5(content).hexdigest()
            fields_sig = hashlib.md5(
                json.dumps(sorted(target_fields or []), ensure_ascii=False).encode()
            ).hexdigest()[:8]
            cache_key = f"{content_hash}_{fields_sig}"

            cached_doc = (
                db.query(Document)
                .filter(
                    Document.extraction_cache_key == cache_key,
                    Document.status == "extracted",
                    Document.is_current == True,  # noqa: E712
                )
                .first()
            )
            if cached_doc:
                # Verify the cached doc still has ExtractedData
                ed_count = db.query(ExtractedData).filter(
                    ExtractedData.document_id == cached_doc.id
                ).count()
                if ed_count > 0:
                    _logger.info(
                        "Extraction cache hit: doc=%s cache_key=%s (%d items), skipping re-extraction",
                        cached_doc.filename, cache_key, ed_count,
                    )
                    cache_hit_doc_ids.append(cached_doc.id)
                    continue

            file_path = build_unique_upload_path(filename)
            with open(file_path, "wb") as f:
                f.write(content)
            persisted_paths.append(file_path)

            doc = create_document_version_record(
                db,
                filename=filename,
                file_type=ext.lstrip("."),
                file_path=file_path,
                file_size=len(content),
                status="uploaded",
                trigger="quick_fill_upload",
            )
            doc.content_hash = content_hash
            doc.extraction_cache_key = cache_key
            db.commit()
            prune_document_versions(db, doc.doc_group_key)
            uploaded_docs.append(doc)
            docs_needing_extraction.append(doc)

        if not uploaded_docs and not cache_hit_doc_ids:
            raise ValueError("no source documents uploaded")

        used_doc_ids: List[int] = list(cache_hit_doc_ids)  # 方案D: 缓存命中的直接加入
        if len(docs_needing_extraction) == 1:
            # Single document: extract directly without thread pool overhead
            extraction_service.extract_document(
                db,
                docs_needing_extraction[0].id,
                extract_profile=extract_profile,
                target_fields=target_fields,
                template_context=template_context,
            )
            used_doc_ids.append(docs_needing_extraction[0].id)
        elif len(docs_needing_extraction) > 1:
            # Multiple documents: extract in parallel with independent DB sessions
            from concurrent.futures import ThreadPoolExecutor, as_completed
            import logging as _logging

            _par_logger = _logging.getLogger(__name__)

            def _extract_single_doc(doc_id: int) -> tuple:
                thread_db = SessionLocal()
                try:
                    extraction_service.extract_document(
                        thread_db,
                        doc_id,
                        extract_profile=extract_profile,
                        target_fields=target_fields,
                        template_context=template_context,
                    )
                    return doc_id, None
                except Exception as exc:
                    _par_logger.error("Parallel extraction failed for doc %s: %s", doc_id, exc)
                    return doc_id, exc
                finally:
                    thread_db.close()

            max_workers = min(len(docs_needing_extraction), 3)
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {
                    executor.submit(_extract_single_doc, doc.id): doc
                    for doc in docs_needing_extraction
                }
                extraction_errors: List[str] = []
                for future in as_completed(futures):
                    doc_id, error = future.result()
                    if error:
                        extraction_errors.append(f"{futures[future].filename}: {error}")
                    else:
                        used_doc_ids.append(doc_id)

            if not used_doc_ids:
                raise ValueError(f"所有源文档提取失败: {'; '.join(extraction_errors)}")
            if extraction_errors:
                _par_logger.warning(
                    "Partial extraction failure (%d/%d succeeded): %s",
                    len(used_doc_ids), len(uploaded_docs),
                    "; ".join(extraction_errors),
                )

        result = table_fill_service.fill_template(
            db,
            template_path,
            template_filename,
            used_doc_ids,
            fill_strategy=fill_strategy,
            header_match_mode=header_match_mode,
            constraint_result=constraint_result,
            pre_parsed_template_structure=template_structure,  # 方案B: 避免重复解析模板
        )
        result["uploaded_documents"] = [_serialize_doc(db, doc) for doc in uploaded_docs]
        result["used_doc_ids"] = used_doc_ids
        # Override response_time with total wall-clock time (extraction + fill)
        result["response_time"] = round(time.time() - wall_start, 2)
        if constraint_result.get("active"):
            result["constraint_summary"] = constraint_result.get("summary_rows", [])
            if constraint_result.get("conflict"):
                result["constraint_conflict"] = constraint_result.get("conflict")
        return result
    finally:
        db.close()


def _run_strategy_preview_in_thread(
    template_path: str,
    template_filename: str,
    source_payloads: List[Dict[str, Any]],
    selected_doc_ids: Optional[List[int]],
    constraint_text: Optional[str] = None,
    constraint_file: Optional[Dict[str, Any]] = None,
    merge_policy: str = "auto",
) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        parser = get_parser(template_path)
        template_structure = parser.get_template_structure(template_path)
        source_contexts: List[Dict[str, Any]] = []

        if source_payloads:
            for payload in source_payloads:
                source_contexts.append(
                    _build_source_preview_context_from_payload(
                        str(payload["filename"]),
                        payload["content"],
                    )
                )
        elif selected_doc_ids:
            docs = (
                db.query(Document)
                .filter(Document.is_current == True, Document.id.in_(selected_doc_ids))  # noqa: E712
                .all()
            )
            for doc in docs:
                source_contexts.append(_build_source_preview_context_from_doc(doc))

        constraint_result = constraint_service.analyze_constraints(
            template_filename,
            template_structure,
            source_contexts,
            constraint_text=constraint_text,
            constraint_file=constraint_file,
        )
        if constraint_result.get("active") and merge_policy != "auto":
            constraint_result.setdefault("parsed", {})["merge_policy"] = merge_policy

        preview = table_fill_service.preview_fill_strategy(
            template_filename,
            template_structure,
            source_contexts,
            constraint_result=constraint_result,
        )
        return {
            "preview": preview,
            "constraint_result": constraint_result,
        }
    finally:
        db.close()


@router.post("/upload-and-fill")
async def upload_template_and_fill(
    file: UploadFile = File(...),
    doc_ids: Optional[str] = Form(None),
    fill_strategy: str = Form("auto"),
    header_match_mode: str = Form("expanded"),
    constraint_text: Optional[str] = Form(None),
    constraint_file: Optional[UploadFile] = File(None),
    merge_policy: str = Form("auto"),
    execution_plan: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in SUPPORTED_TEMPLATE_TYPES:
        raise HTTPException(status_code=400, detail=f"不支持的模板格式: {ext}，仅支持 .docx 和 .xlsx")

    selected_doc_ids = _parse_doc_ids(doc_ids)
    fill_strategy = _normalize_fill_strategy(fill_strategy)
    header_match_mode = _normalize_header_match_mode(header_match_mode)
    merge_policy = _normalize_merge_policy(merge_policy)
    execution_plan_payload = _parse_execution_plan_payload(execution_plan)

    template_path = _build_uploaded_template_path(file.filename)
    template_content = await file.read()
    with open(template_path, "wb") as f:
        f.write(template_content)

    constraint_file_payload = None
    if constraint_file is not None and constraint_file.filename:
        constraint_file_payload = {
            "filename": constraint_file.filename,
            "content": await constraint_file.read(),
        }

    context_signature = _build_plan_context_signature(
        file.filename,
        template_content,
        selected_doc_ids=selected_doc_ids,
        constraint_text=constraint_text,
        constraint_file=constraint_file_payload,
    )
    if execution_plan_payload:
        try:
            execution_plan_payload = validate_execution_plan(execution_plan_payload, context_signature=context_signature)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if str(execution_plan_payload.get("action", "") or "execute").strip().lower() == "cancel":
            raise HTTPException(status_code=400, detail="已取消本次填写，请重新选择填写方式。")

    constraint_result = None
    if selected_doc_ids and (constraint_text or constraint_file_payload or execution_plan_payload):
        parser = get_parser(template_path)
        template_structure = parser.get_template_structure(template_path)
        docs = (
            db.query(Document)
            .filter(Document.is_current == True, Document.id.in_(selected_doc_ids))  # noqa: E712
            .all()
        )
        source_contexts = [_build_source_preview_context_from_doc(doc) for doc in docs]
        constraint_result = constraint_service.analyze_constraints(
            file.filename,
            template_structure,
            source_contexts,
            constraint_text=constraint_text,
            constraint_file=constraint_file_payload,
        )
        if constraint_result.get("active") and merge_policy != "auto" and not execution_plan_payload:
            constraint_result.setdefault("parsed", {})["merge_policy"] = merge_policy
        constraint_result = _apply_execution_plan_to_constraints(constraint_result, execution_plan_payload)

    if execution_plan_payload:
        execution = dict(execution_plan_payload.get("execution", {}) or {})
        if str(execution_plan_payload.get("action", "") or "execute").strip().lower() == "cancel":
            raise HTTPException(status_code=400, detail="已取消本次填写，请重新选择填写方式。")
        fill_strategy = _normalize_fill_strategy(execution.get("fill_strategy"))
        header_match_mode = _normalize_header_match_mode(execution.get("header_match_mode"))
        merge_policy = _normalize_merge_policy(execution.get("merge_policy"))
        if constraint_result and constraint_result.get("active"):
            constraint_result.setdefault("parsed", {})["merge_policy"] = merge_policy

    # Deduplication: reject if a fill for the same template is already processing
    from datetime import datetime, timedelta
    cutoff = datetime.utcnow() - timedelta(seconds=30)
    existing_fill = (
        db.query(TableFillRecord)
        .filter(
            TableFillRecord.template_filename == (file.filename or "unknown"),
            TableFillRecord.status == "processing",
            TableFillRecord.created_at >= cutoff,
        )
        .first()
    )
    if existing_fill:
        raise HTTPException(
            status_code=409,
            detail="该模板正在填写中，请等待完成后再提交",
        )

    try:
        result = await asyncio.to_thread(
            _run_fill_in_thread,
            template_path,
            file.filename,
            selected_doc_ids,
            fill_strategy,
            header_match_mode,
            constraint_result,
        )
        if constraint_result and constraint_result.get("active"):
            result["constraint_summary"] = list(constraint_result.get("summary_rows", []) or [])
            if constraint_result.get("conflict"):
                result["constraint_conflict"] = dict(constraint_result.get("conflict") or {})
        return {
            "success": True,
            "message": f"表格填写完成，耗时 {result['response_time']} 秒",
            "data": result,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"表格填写失败: {str(e)}")
    finally:
        try:
            if os.path.exists(template_path):
                os.remove(template_path)
        except OSError:
            pass


@router.post("/strategy-preview")
async def preview_fill_strategy(
    template_file: UploadFile = File(...),
    source_files: Optional[List[UploadFile]] = File(None),
    doc_ids: Optional[str] = Form(None),
    constraint_text: Optional[str] = Form(None),
    constraint_file: Optional[UploadFile] = File(None),
    merge_policy: str = Form("auto"),
):
    template_ext = Path(template_file.filename or "").suffix.lower()
    if template_ext not in SUPPORTED_TEMPLATE_TYPES:
        raise HTTPException(status_code=400, detail=f"不支持的模板格式: {template_ext}，仅支持 .docx 和 .xlsx")

    selected_doc_ids = _parse_doc_ids(doc_ids)
    if not source_files and not selected_doc_ids:
        raise HTTPException(status_code=400, detail="请上传源文档，或至少选择一份已提取文档")

    merge_policy = _normalize_merge_policy(merge_policy)

    source_payloads: List[Dict[str, Any]] = []
    for source_file in source_files or []:
        ext = Path(source_file.filename or "").suffix.lower()
        if ext not in SUPPORTED_DOC_TYPES:
            raise HTTPException(status_code=400, detail=f"不支持的源文档格式: {ext}")
        content = await source_file.read()
        source_payloads.append({"filename": source_file.filename, "content": content})

    constraint_file_payload = None
    if constraint_file is not None and constraint_file.filename:
        constraint_file_payload = {
            "filename": constraint_file.filename,
            "content": await constraint_file.read(),
        }

    template_path = _build_uploaded_template_path(template_file.filename)
    with open(template_path, "wb") as f:
        template_content = await template_file.read()
        f.write(template_content)

    context_signature = _build_plan_context_signature(
        template_file.filename,
        template_content,
        source_payloads=source_payloads,
        selected_doc_ids=selected_doc_ids,
        constraint_text=constraint_text,
        constraint_file=constraint_file_payload,
    )

    try:
        result = await asyncio.to_thread(
            _run_strategy_preview_in_thread,
            template_path,
            template_file.filename,
            source_payloads,
            selected_doc_ids,
            constraint_text,
            constraint_file_payload,
            merge_policy,
        )
        preview = attach_execution_plans(
            dict(result.get("preview", {}) or {}),
            parsed_constraints=((result.get("constraint_result") or {}).get("parsed") or {}),
            context_signature=context_signature,
        )
        return {"success": True, "data": preview}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"策略预判失败: {str(e)}")
    finally:
        try:
            if os.path.exists(template_path):
                os.remove(template_path)
        except OSError:
            pass


def _run_fill_background(
    record_id: int,
    template_path: str,
    template_filename: str,
    source_payloads: List[Dict[str, Any]],
    extract_profile: str,
    fill_strategy: str,
    header_match_mode: str,
    constraint_text: Optional[str],
    constraint_file_payload: Optional[Dict[str, Any]],
    merge_policy: str,
    cancel_event: threading.Event,
):
    """Execute fill synchronously inside the thread pool.

    This function runs entirely in a _fill_thread_pool worker thread,
    NOT in the asyncio event loop, so it never blocks HTTP request handling.
    """
    db = SessionLocal()
    try:
        _broadcast_sse_event("fill_status", {
            "id": record_id, "status": "processing",
            "template_filename": template_filename,
            "message": "正在提取源文件并填表...",
        })

        if cancel_event.is_set():
            record = db.query(TableFillRecord).filter(TableFillRecord.id == record_id).first()
            if record:
                record.status = "cancelled"
                record.error_message = "用户手动取消"
                db.commit()
            _broadcast_sse_event("fill_status", {
                "id": record_id, "status": "cancelled",
                "message": "已取消",
            })
            return

        # Direct synchronous call — no nested submit, no blocking poll
        result = _run_upload_documents_and_fill_in_thread(
            template_path,
            template_filename,
            source_payloads,
            extract_profile,
            fill_strategy,
            header_match_mode,
            constraint_text,
            constraint_file_payload,
            merge_policy,
        )

        # Check cancel again after long-running fill
        if cancel_event.is_set():
            record = db.query(TableFillRecord).filter(TableFillRecord.id == record_id).first()
            if record:
                record.status = "cancelled"
                record.error_message = "用户手动取消"
                db.commit()
            _broadcast_sse_event("fill_status", {
                "id": record_id, "status": "cancelled",
                "message": "已取消",
            })
            return

        # Update the pending record with actual result data
        record = db.query(TableFillRecord).filter(TableFillRecord.id == record_id).first()
        if record:
            record.status = "completed"
            record.output_filename = result.get("output_filename", "")
            actual_output_path = str(OUTPUT_DIR / result.get("output_filename", ""))
            if os.path.exists(actual_output_path):
                record.output_path = actual_output_path
            record.response_time = result.get("response_time", 0)
            record.source_doc_ids = json.dumps(result.get("used_doc_ids", []))
            coverage = result.get("fill_data", {}).get("coverage_summary")
            if coverage:
                record.coverage_summary = coverage
            db.commit()

        _broadcast_sse_event("fill_status", {
            "id": record_id, "status": "completed",
            "template_filename": template_filename,
            "output_filename": result.get("output_filename", ""),
            "response_time": result.get("response_time", 0),
            "message": f"填表完成，耗时 {result.get('response_time', 0)} 秒",
        })
    except Exception as exc:
        _logger.error("Background fill failed for record %s: %s", record_id, exc)
        record = db.query(TableFillRecord).filter(TableFillRecord.id == record_id).first()
        if record and record.status == "processing":
            record.status = "error"
            record.error_message = str(exc)[:500]
            record.error_stage = "background_fill"
            db.commit()
        _broadcast_sse_event("fill_status", {
            "id": record_id, "status": "error",
            "template_filename": template_filename,
            "error_message": str(exc)[:200],
            "message": f"填表失败: {str(exc)[:100]}",
        })
    finally:
        _active_fill_cancel_events.pop(record_id, None)
        db.close()
        try:
            if os.path.exists(template_path):
                os.remove(template_path)
        except OSError:
            pass


@router.post("/upload-documents-and-fill")
async def upload_documents_and_fill(
    template_file: UploadFile = File(...),
    source_files: List[UploadFile] = File(...),
    extract_profile: str = Form("balanced"),
    fill_strategy: str = Form("auto"),
    header_match_mode: str = Form("expanded"),
    constraint_text: Optional[str] = Form(None),
    constraint_file: Optional[UploadFile] = File(None),
    merge_policy: str = Form("auto"),
    execution_plan: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    # Capture the event loop on first request so background threads can use it.
    _set_main_event_loop()

    template_ext = Path(template_file.filename or "").suffix.lower()
    if template_ext not in SUPPORTED_TEMPLATE_TYPES:
        raise HTTPException(status_code=400, detail=f"不支持的模板格式: {template_ext}，仅支持 .docx 和 .xlsx")

    if extract_profile not in {"fast", "balanced", "accurate"}:
        raise HTTPException(status_code=400, detail=f"不支持的提取模式: {extract_profile}")

    if not source_files:
        raise HTTPException(status_code=400, detail="请至少上传一个源文档")

    fill_strategy = _normalize_fill_strategy(fill_strategy)
    header_match_mode = _normalize_header_match_mode(header_match_mode)
    merge_policy = _normalize_merge_policy(merge_policy)
    execution_plan_payload = _parse_execution_plan_payload(execution_plan)

    constraint_file_payload = None
    if constraint_file is not None and constraint_file.filename:
        constraint_file_payload = {
            "filename": constraint_file.filename,
            "content": await constraint_file.read(),
        }

    source_payloads: List[Dict[str, Any]] = []
    for source_file in source_files:
        ext = Path(source_file.filename or "").suffix.lower()
        if ext not in SUPPORTED_DOC_TYPES:
            raise HTTPException(status_code=400, detail=f"不支持的源文档格式: {ext}")
        content = await source_file.read()
        source_payloads.append(
            {
                "filename": source_file.filename,
                "content": content,
            }
        )

    template_path = _build_uploaded_template_path(template_file.filename)
    with open(template_path, "wb") as f:
        template_content = await template_file.read()
        f.write(template_content)

    context_signature = _build_plan_context_signature(
        template_file.filename,
        template_content,
        source_payloads=source_payloads,
        constraint_text=constraint_text,
        constraint_file=constraint_file_payload,
    )
    if execution_plan_payload:
        try:
            execution_plan_payload = validate_execution_plan(execution_plan_payload, context_signature=context_signature)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if str(execution_plan_payload.get("action", "") or "execute").strip().lower() == "cancel":
            raise HTTPException(status_code=400, detail="已取消本次填写，请重新选择填写方式。")
        execution = dict(execution_plan_payload.get("execution", {}) or {})
        fill_strategy = _normalize_fill_strategy(execution.get("fill_strategy"))
        header_match_mode = _normalize_header_match_mode(execution.get("header_match_mode"))
        merge_policy = _normalize_merge_policy(execution.get("merge_policy"))

    # Deduplication: reject if a processing/pending record for the same template
    # was created within the last 15s.  This guards against concurrent submissions
    # that slip through the frontend's ref-based guard.  We use a safe read-only
    # query (no FOR UPDATE / locking) to avoid deadlock risk.
    from datetime import datetime, timedelta
    cutoff = datetime.utcnow() - timedelta(seconds=15)
    existing = (
        db.query(TableFillRecord)
        .filter(
            TableFillRecord.template_filename == (template_file.filename or "unknown"),
            TableFillRecord.status.in_(["processing", "pending"]),
            TableFillRecord.created_at >= cutoff,
        )
        .first()
    )
    if existing:
        return {
            "success": True,
            "message": "该模板已在处理中，请勿重复提交",
            "data": {
                "id": existing.id,
                "status": "processing",
                "template_filename": existing.template_filename,
            },
        }


    # Create a pending fill record immediately
    record = TableFillRecord(
        template_filename=template_file.filename or "unknown",
        output_filename="",
        output_path="",
        status="processing",
        source_doc_ids="[]",
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    record_id = record.id

    cancel_event = threading.Event()
    _active_fill_cancel_events[record_id] = cancel_event

    # Submit to dedicated thread pool — does NOT block the event loop
    _fill_thread_pool.submit(
        _run_fill_background,
        record_id,
        template_path,
        template_file.filename,
        source_payloads,
        extract_profile,
        fill_strategy,
        header_match_mode,
        constraint_text,
        constraint_file_payload,
        merge_policy,
        cancel_event,
    )

    return {
        "success": True,
        "message": "任务已开始处理",
        "data": {
            "id": record_id,
            "status": "processing",
            "template_filename": template_file.filename,
        },
    }


@router.get("/download/{record_id}")
async def download_filled_table(record_id: int, db: Session = Depends(get_db)):
    record = db.query(TableFillRecord).filter(TableFillRecord.id == record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")

    if not os.path.exists(record.output_path):
        raise HTTPException(status_code=404, detail="文件不存在")

    from urllib.parse import quote
    encoded_filename = quote(record.output_filename, safe="")
    response = FileResponse(
        path=record.output_path,
        media_type="application/octet-stream",
    )
    response.headers["Content-Disposition"] = (
        f'attachment; filename="{encoded_filename}"; '
        f"filename*=UTF-8''{encoded_filename}"
    )
    return response


_last_stale_recovery = 0.0  # epoch timestamp of last recovery run


@router.get("/history")
async def get_fill_history(
    limit: int = Query(120, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    global _last_stale_recovery
    now = time.time()
    if now - _last_stale_recovery > 60:  # throttle: at most once per 60s
        _recover_stale_processing_states(db)
        _last_stale_recovery = now
    records = (
        db.query(TableFillRecord)
        .order_by(TableFillRecord.created_at.desc(), TableFillRecord.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "success": True,
        "limit": limit,
        "offset": offset,
        "data": [
            {
                "id": r.id,
                "template_filename": r.template_filename,
                "output_filename": r.output_filename,
                "response_time": r.response_time,
                "status": r.status,
                "source_doc_ids": _parse_json_list_or_empty(r.source_doc_ids),
                "error_stage": r.error_stage or "",
                "error_message": r.error_message or "",
                "coverage_summary": r.coverage_summary or {},
                "created_at": r.created_at.isoformat() if r.created_at else "",
            }
            for r in records
        ],
    }


def _rename_fill_record_impl(record_id: int, payload: FillRecordRenameRequest, db: Session) -> Dict[str, Any]:
    record = db.query(TableFillRecord).filter(TableFillRecord.id == record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="填写记录不存在")

    if not record.output_path or not os.path.exists(record.output_path):
        raise HTTPException(status_code=404, detail="输出文件不存在")

    try:
        new_output_filename = _sanitize_output_filename(payload.output_filename, record.output_filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    current_path = Path(record.output_path)
    new_output_path = current_path.with_name(new_output_filename)

    if new_output_path != current_path and new_output_path.exists():
        raise HTTPException(status_code=409, detail="已有同名输出文件，请换一个名称")

    try:
        if new_output_path != current_path:
            os.replace(str(current_path), str(new_output_path))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"重命名输出文件失败: {exc}")

    record.output_filename = new_output_filename
    record.output_path = str(new_output_path)
    db.commit()

    return {
        "success": True,
        "message": f"文件名已更新为 {new_output_filename}",
        "data": {
            "id": record.id,
            "output_filename": record.output_filename,
        },
    }


@router.put("/history/{record_id}")
async def rename_fill_record(
    record_id: int,
    payload: FillRecordRenameRequest,
    db: Session = Depends(get_db),
):
    return _rename_fill_record_impl(record_id, payload, db)


@router.post("/history/{record_id}/rename")
async def rename_fill_record_post(
    record_id: int,
    payload: FillRecordRenameRequest,
    db: Session = Depends(get_db),
):
    return _rename_fill_record_impl(record_id, payload, db)


@router.delete("/history/{record_id}")
async def delete_fill_record(record_id: int, db: Session = Depends(get_db)):
    record = db.query(TableFillRecord).filter(TableFillRecord.id == record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")

    if record.output_path and os.path.exists(record.output_path):
        os.remove(record.output_path)

    db.delete(record)
    db.commit()
    return {"success": True, "message": f"已删除记录 {record.template_filename}"}


@router.post("/history/{record_id}/cancel")
async def cancel_fill_task(record_id: int, db: Session = Depends(get_db)):
    """Cancel a processing fill task."""
    record = db.query(TableFillRecord).filter(TableFillRecord.id == record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    if record.status != "processing":
        raise HTTPException(status_code=400, detail="只能取消进行中的任务")

    cancel_event = _active_fill_cancel_events.get(record_id)
    if cancel_event:
        cancel_event.set()
    else:
        # No active event — task may have already finished, force-update status
        record.status = "cancelled"
        record.error_message = "用户手动取消"
        db.commit()

    return {"success": True, "message": "已发送取消请求"}


@router.get("/fill-events")
async def fill_events():
    """SSE endpoint for real-time fill status updates."""
    global _sse_subscriber_counter

    with _sse_lock:
        _sse_subscriber_counter += 1
        subscriber_id = _sse_subscriber_counter
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        _sse_subscribers[subscriber_id] = queue

    async def event_generator():
        try:
            # Send initial heartbeat
            yield {"event": "connected", "data": json.dumps({"subscriber_id": subscriber_id})}
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=30)
                    yield msg
                except asyncio.TimeoutError:
                    # Send heartbeat to keep connection alive
                    yield {"event": "heartbeat", "data": "{}"}
        except asyncio.CancelledError:
            pass
        finally:
            with _sse_lock:
                _sse_subscribers.pop(subscriber_id, None)

    return EventSourceResponse(event_generator())
