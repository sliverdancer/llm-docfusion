"""
Document operations APIs: AI edit + editor versioning.
"""
from __future__ import annotations

import asyncio
import datetime
import difflib
import html as html_module
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker
from starlette.background import BackgroundTask

from config import DOC_OP_LLM_MAX_RETRIES, DOC_OP_LLM_TIMEOUT_SECONDS, EDITOR_SOURCE_DIR, EDITOR_TEMPLATE_DIR
from database import EditorDocument, EditorVersion, OperationLog, get_db
from services.doc_editor_conversion import (
    DOCX_MIME_TYPE,
    convert_docx_to_semantic_html,
    normalize_semantic_html_for_diff,
    replace_embedded_asset_urls_with_placeholders,
    restore_embedded_asset_urls,
    sanitize_docx_download_name,
    write_semantic_html_to_docx,
)
from services.doc_source_conversion import (
    convert_markdown_to_editor_html,
    convert_pdf_parse_to_editor_html,
    convert_plain_text_to_html,
    detect_default_editing_mode,
    detect_line_ending,
    export_editor_html_to_pdf,
    export_markdown_with_patch,
    export_pdf_with_annotations,
    html_to_plain_text,
    read_text_file,
    save_editor_source_file,
    serialize_html_to_markdown,
)
from services.doc_operation_router import (
    DocOpRouteError,
    execute_doc_operation_plan,
    plan_doc_operation_with_execution_hint,
    resolve_doc_operation_result_mode,
)
from services.version_service import add_editor_version, create_editor_document

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/doc-ops", tags=["doc-ops"])
_DOC_OP_TASKS: Dict[str, Dict[str, Any]] = {}
_DOC_OP_TASKS_LOCK = threading.Lock()
_DOC_OP_TASK_TTL_SECONDS = 2 * 60 * 60

class DocOpRequest(BaseModel):
    instruction: str
    html_content: str
    selection_text: str = ""
    editor_document_id: Optional[int] = None


class EditorOpenRequest(BaseModel):
    editor_document_id: Optional[int] = None
    create_new: bool = False
    title: str = ""
    source_filename: str = ""
    html_content: str = ""


class ManualVersionRequest(BaseModel):
    html_content: Optional[str] = None
    note: str = ""


class EditorSettingsRequest(BaseModel):
    editing_mode: Optional[str] = None
    source_metadata: Optional[Dict[str, Any]] = None


class ExportFileRequest(BaseModel):
    html: str
    filename: str = ""
    editor_document_id: Optional[int] = None
    target_format: Optional[str] = None
    pdf_annotations: Optional[list[Dict[str, Any]]] = None


def _serialize_editor_doc(doc: EditorDocument):
    return {
        "id": doc.id,
        "title": doc.title,
        "source_filename": doc.source_filename,
        "current_html": doc.current_html or "",
        "source_format": doc.source_format or "docx",
        "editing_mode": doc.editing_mode or "rich",
        "source_metadata": doc.source_metadata or {},
        "created_at": doc.created_at.isoformat() if doc.created_at else "",
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else "",
    }


def _serialize_editor_version(v: EditorVersion):
    return {
        "id": v.id,
        "editor_document_id": v.editor_document_id,
        "version_no": int(v.version_no or 1),
        "trigger": v.trigger or "",
        "note": v.note or "",
        "created_at": v.created_at.isoformat() if v.created_at else "",
    }


def _get_editor_doc_or_404(db: Session, editor_document_id: int) -> EditorDocument:
    doc = db.query(EditorDocument).filter(EditorDocument.id == editor_document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="editor document not found")
    return doc


def _cleanup_temp_file(path: str) -> None:
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            logger.warning("failed to remove temporary file: %s", path)


def _normalize_editor_filename(original_name: str, fallback_stem: str, default_ext: str) -> str:
    ext = Path(original_name or "").suffix.lower()
    safe_stem = re.sub(r"[<>:\"/\\\\|?*\\x00-\\x1F]+", "_", Path(original_name or fallback_stem).stem).strip("._ ")
    stem = safe_stem or fallback_stem
    return f"{stem}{ext if ext else default_ext}"


def _encode_notice_items(items: Any) -> str:
    payload = [str(item or "").strip() for item in list(items or []) if str(item or "").strip()]
    return json.dumps(payload[:3], ensure_ascii=True)


def _infer_export_format(editor_doc: Optional[EditorDocument], requested: str = "") -> str:
    target = (requested or "").strip().lower()
    if target:
        return target
    if not editor_doc:
        return "docx"
    source_format = (editor_doc.source_format or "docx").lower()
    editing_mode = (editor_doc.editing_mode or "rich").lower()
    if source_format == "txt":
        return "txt"
    if source_format == "md":
        return "md"
    if source_format == "pdf":
        return "pdf" if editing_mode == "preserve" else "docx"
    return "docx"


def _build_editor_source_html(file_ext: str, tmp_path: str) -> tuple[str, str, str, dict[str, Any], str]:
    ext = (file_ext or "").lower()
    if ext == ".txt":
        text = read_text_file(tmp_path)
        return convert_plain_text_to_html(text), "txt", "plain", {"line_ending": detect_line_ending(text)}, text
    if ext == ".md":
        text = read_text_file(tmp_path)
        return convert_markdown_to_editor_html(text), "md", "preserve", {"line_ending": detect_line_ending(text)}, text
    if ext == ".pdf":
        from parsers import get_parser

        parsed = get_parser(tmp_path).parse(tmp_path, profile="accurate")
        metadata = parsed.get("metadata", {}) or {}
        return (
            convert_pdf_parse_to_editor_html(parsed),
            "pdf",
            "preserve",
            {
                "page_count": int(metadata.get("page_count", 0) or 0),
                "annotations": [],
                "preserve_note": "保真模式下正文不会被直接改写，当前支持批注备注导出。",
            },
            "",
        )
    if ext == ".docx":
        return convert_docx_to_semantic_html(tmp_path), "docx", "rich", {}, ""
    if ext == ".doc":
        from parsers import get_parser

        parsed = get_parser(tmp_path).parse(tmp_path, profile="accurate")
        text_content = parsed.get("full_text") or parsed.get("text_content") or ""
        return convert_plain_text_to_html(text_content), "doc", "rich", {}, text_content
    raise HTTPException(status_code=400, detail=f"unsupported import type: {ext}")


def _utcnow_iso() -> str:
    return datetime.datetime.utcnow().isoformat()


def _build_doc_op_processing_placeholder(progress: Dict[str, Any], instruction: str) -> str:
    total_segments = int(progress.get("total_segments", 0) or 0)
    total_batches = int(progress.get("total_batches", 0) or 0)
    summary_parts = []
    if total_segments > 0:
        summary_parts.append(f"预计处理 {total_segments} 段")
    if total_batches > 0:
        summary_parts.append(f"{total_batches} 批")
    summary = "，".join(summary_parts) if summary_parts else "正在后台生成内容"
    safe_instruction = html_module.escape(str(instruction or "").strip())
    return (
        '<div class="doc-generated-summary">'
        f'{html_module.escape(summary)}，首批结果生成后会自动显示。'
        "</div>"
        '<div class="doc-generated-placeholder">'
        f"<p>当前任务：{safe_instruction}</p>"
        "<p>正在准备翻译内容，右侧结果窗会逐步刷新。</p>"
        "</div>"
    )



def _compute_doc_op_progress_floor(progress: Dict[str, Any]) -> float:
    phase = str(progress.get("phase") or "queued")
    total_segments = max(0, int(progress.get("total_segments", 0) or 0))
    completed_segments = max(0, int(progress.get("completed_segments", 0) or 0))
    total_batches = max(0, int(progress.get("total_batches", 0) or 0))

    if phase == "completed":
        return 1.0
    if phase == "finalizing":
        return 0.97
    if phase == "translating":
        if total_segments <= 0:
            return 0.18
        ratio = float(completed_segments) / float(total_segments)
        return min(0.94, max(0.18, 0.18 + ratio * 0.76))
    if phase == "dispatching":
        return 0.12 if total_batches else 0.08
    if phase == "queued":
        return 0.06 if (total_segments or total_batches) else 0.03
    return 0.0


def _normalize_doc_op_progress(progress: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    payload = dict(progress or {})
    try:
        current_percentage = float(payload.get("percentage", 0.0) or 0.0)
    except (TypeError, ValueError):
        current_percentage = 0.0
    floor = _compute_doc_op_progress_floor(payload)
    if str(payload.get("phase") or "queued") == "completed":
        current_percentage = 1.0
    else:
        current_percentage = max(current_percentage, floor)
    payload["percentage"] = max(0.0, min(1.0, current_percentage))
    return payload


def _build_doc_op_sse_event(event_name: str, payload: Dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

def _prune_doc_op_tasks() -> None:
    cutoff = time.time() - _DOC_OP_TASK_TTL_SECONDS
    with _DOC_OP_TASKS_LOCK:
        stale_ids = [
            task_id
            for task_id, task in _DOC_OP_TASKS.items()
            if task.get("status") != "processing" and float(task.get("updated_ts", 0.0) or 0.0) < cutoff
        ]
        for task_id in stale_ids:
            _DOC_OP_TASKS.pop(task_id, None)


def _store_doc_op_task(task_id: str, payload: Dict[str, Any]) -> None:
    _prune_doc_op_tasks()
    if isinstance(payload.get("progress"), dict):
        payload = dict(payload)
        payload["progress"] = _normalize_doc_op_progress(payload.get("progress"))
    with _DOC_OP_TASKS_LOCK:
        _DOC_OP_TASKS[task_id] = payload


def _update_doc_op_task(task_id: str, **changes: Any) -> None:
    if isinstance(changes.get("progress"), dict):
        changes["progress"] = _normalize_doc_op_progress(changes.get("progress"))
    with _DOC_OP_TASKS_LOCK:
        task = _DOC_OP_TASKS.get(task_id)
        if not task:
            return
        task.update(changes)
        task["updated_at"] = _utcnow_iso()
        task["updated_ts"] = time.time()


def _get_doc_op_task(task_id: str) -> Optional[Dict[str, Any]]:
    _prune_doc_op_tasks()
    with _DOC_OP_TASKS_LOCK:
        task = _DOC_OP_TASKS.get(task_id)
        if not task:
            return None
        payload = {
            key: value
            for key, value in task.items()
            if key not in {"updated_ts", "embedded_asset_map", "sanitized_html", "selection_text", "plan"}
        }
        if isinstance(payload.get("progress"), dict):
            payload["progress"] = _normalize_doc_op_progress(payload.get("progress"))
        return payload


def _run_doc_op_task(
    task_id: str,
    instruction: str,
    sanitized_html: str,
    selection_text: str,
    editor_document_id: Optional[int],
    embedded_asset_map: Dict[str, str],
    plan,
    session_factory,
) -> None:
    started_at = time.time()
    thread_db = session_factory()
    heartbeat_stop = threading.Event()

    def _heartbeat() -> None:
        while not heartbeat_stop.wait(1.0):
            task = _get_doc_op_task(task_id)
            if not task or task.get("status") != "processing":
                return
            progress = _normalize_doc_op_progress(task.get("progress") or {})
            progress["elapsed_seconds"] = round(max(0.0, time.time() - started_at), 1)
            if progress.get("phase") == "queued":
                progress["phase"] = "dispatching"
            _update_doc_op_task(task_id, progress=progress)

    heartbeat_thread = threading.Thread(target=_heartbeat, daemon=True)
    heartbeat_thread.start()
    try:
        def _handle_progress(progress: Dict[str, Any]) -> None:
            serialized_progress = {
                key: value
                for key, value in (progress or {}).items()
                if key not in {"translated_map", "result_html", "result_title"}
            }
            serialized_progress["elapsed_seconds"] = round(max(0.0, time.time() - started_at), 1)
            changes: Dict[str, Any] = {"progress": serialized_progress}
            if progress.get("result_title"):
                changes["result_title"] = progress.get("result_title")
            if progress.get("result_html") is not None:
                changes["result_html"] = restore_embedded_asset_urls(str(progress.get("result_html") or ""), embedded_asset_map)
            if serialized_progress.get("message"):
                changes["user_hint"] = str(serialized_progress.get("message") or "")
            _update_doc_op_task(task_id, **changes)

        result = execute_doc_operation_plan(
            instruction,
            sanitized_html,
            selection_text,
            DOC_OP_LLM_TIMEOUT_SECONDS,
            DOC_OP_LLM_MAX_RETRIES,
            plan=plan,
            session_factory=session_factory,
            progress_callback=_handle_progress,
        )
        result_html = restore_embedded_asset_urls(result.html, embedded_asset_map)
        result_panel_html = restore_embedded_asset_urls(result.result_html, embedded_asset_map)
        duration = round(time.time() - started_at, 2)

        version_info = None
        if editor_document_id and result.result_mode == "document":
            editor_doc = thread_db.query(EditorDocument).filter(EditorDocument.id == editor_document_id).first()
            if editor_doc:
                version = add_editor_version(
                    thread_db,
                    editor_document=editor_doc,
                    html_content=result_html,
                    trigger="execute",
                    note=instruction[:500],
                )
                version_info = _serialize_editor_version(version)
            else:
                thread_db.commit()
        else:
            thread_db.commit()

        thread_db.add(
            OperationLog(
                event_type="doc_edit",
                document_name="在线编辑器",
                detail=f"{result.route}/{result.scope}: {instruction[:80]}",
                result_count=1,
                duration=duration,
                status="success",
            )
        )
        thread_db.commit()

        current_progress = (_get_doc_op_task(task_id) or {}).get("progress") or {}
        final_progress = dict(current_progress)
        final_progress.update(
            {
                "phase": "completed",
                "message": result.user_hint or str(final_progress.get("message") or "任务已完成。"),
                "percentage": 1.0,
            }
        )
        _update_doc_op_task(
            task_id,
            status="success",
            error="",
            progress=final_progress,
            result_title=result.result_title,
            result_html=result_panel_html,
            result={
                "html": result_html,
                "instruction": instruction,
                "duration": duration,
                "editor_document_id": editor_document_id,
                "version": version_info,
                "route": result.route,
                "scope": result.scope,
                "parser_source": result.parser_source,
                "reason": result.reason,
                "user_hint": result.user_hint,
                "changed_blocks": result.changed_blocks,
                "result_mode": result.result_mode,
                "result_title": result.result_title,
                "result_html": result_panel_html,
            },
        )
    except DocOpRouteError as exc:
        detail = str(exc)
        duration = round(time.time() - started_at, 2)
        thread_db.add(
            OperationLog(
                event_type="doc_edit",
                document_name="在线编辑器",
                detail=f"rejected: {instruction[:80]} - {detail[:120]}",
                result_count=0,
                duration=duration,
                status="error",
            )
        )
        thread_db.commit()
        _update_doc_op_task(task_id, status="error", error=detail, result=None)
    except Exception as exc:
        detail = f"operation failed: {exc}"
        logger.error("doc operation task failed: %s", exc)
        thread_db.add(
            OperationLog(
                event_type="doc_edit",
                document_name="在线编辑器",
                detail=f"failed: {instruction[:80]} - {str(exc)[:120]}",
                result_count=0,
                duration=round(time.time() - started_at, 2),
                status="error",
            )
        )
        thread_db.commit()
        _update_doc_op_task(task_id, status="error", error=detail, result=None)
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=0.2)
        thread_db.close()


@router.post("/editor/open")
async def open_editor(req: EditorOpenRequest, db: Session = Depends(get_db)):
    editor_doc = None

    if req.editor_document_id and not req.create_new:
        editor_doc = db.query(EditorDocument).filter(EditorDocument.id == req.editor_document_id).first()
        if editor_doc:
            return {"success": True, "data": _serialize_editor_doc(editor_doc)}

    if req.create_new or not req.editor_document_id or not editor_doc:
        editor_doc = create_editor_document(
            db,
            title=req.title,
            source_filename=req.source_filename,
            html_content=req.html_content,
            create_initial_version=bool(req.html_content.strip()),
            trigger="import" if req.source_filename else "create",
            note=req.source_filename[:120] if req.source_filename else "create",
        )
    return {"success": True, "data": _serialize_editor_doc(editor_doc)}


@router.get("/editor/{editor_document_id}/versions")
async def list_editor_versions(editor_document_id: int, db: Session = Depends(get_db)):
    _get_editor_doc_or_404(db, editor_document_id)
    versions = (
        db.query(EditorVersion)
        .filter(EditorVersion.editor_document_id == editor_document_id)
        .order_by(EditorVersion.version_no.desc(), EditorVersion.id.desc())
        .all()
    )
    return {"success": True, "data": [_serialize_editor_version(v) for v in versions]}


@router.post("/editor/{editor_document_id}/versions/manual")
async def create_manual_editor_version(
    editor_document_id: int,
    req: ManualVersionRequest,
    db: Session = Depends(get_db),
):
    editor_doc = _get_editor_doc_or_404(db, editor_document_id)
    html_content = req.html_content if req.html_content is not None else (editor_doc.current_html or "")
    version = add_editor_version(
        db,
        editor_document=editor_doc,
        html_content=html_content,
        trigger="manual",
        note=req.note[:500] if req.note else "manual save",
    )
    return {"success": True, "data": _serialize_editor_version(version)}


@router.post("/editor/{editor_document_id}/settings")
async def update_editor_settings(
    editor_document_id: int,
    req: EditorSettingsRequest,
    db: Session = Depends(get_db),
):
    editor_doc = _get_editor_doc_or_404(db, editor_document_id)
    if req.editing_mode is not None:
        editor_doc.editing_mode = str(req.editing_mode or "").strip().lower() or editor_doc.editing_mode
    if req.source_metadata is not None:
        current = dict(editor_doc.source_metadata or {})
        current.update(req.source_metadata)
        editor_doc.source_metadata = current
    db.commit()
    db.refresh(editor_doc)
    return {"success": True, "data": _serialize_editor_doc(editor_doc)}


@router.get("/editor/{editor_document_id}/versions/diff")
async def get_editor_versions_diff(
    editor_document_id: int,
    from_id: int,
    to_id: int,
    db: Session = Depends(get_db),
):
    _get_editor_doc_or_404(db, editor_document_id)
    from_v = (
        db.query(EditorVersion)
        .filter(EditorVersion.editor_document_id == editor_document_id, EditorVersion.id == from_id)
        .first()
    )
    to_v = (
        db.query(EditorVersion)
        .filter(EditorVersion.editor_document_id == editor_document_id, EditorVersion.id == to_id)
        .first()
    )
    if not from_v or not to_v:
        raise HTTPException(status_code=404, detail="version not found")

    from_lines = normalize_semantic_html_for_diff(from_v.html_content or "").splitlines()
    to_lines = normalize_semantic_html_for_diff(to_v.html_content or "").splitlines()
    diff = "\n".join(
        difflib.unified_diff(
            from_lines,
            to_lines,
            fromfile=f"v{from_v.version_no}",
            tofile=f"v{to_v.version_no}",
            lineterm="",
            n=2,
        )
    )
    return {
        "success": True,
        "data": {
            "from_id": from_v.id,
            "to_id": to_v.id,
            "from_version_no": int(from_v.version_no or 1),
            "to_version_no": int(to_v.version_no or 1),
            "diff": diff,
        },
    }


@router.post("/editor/{editor_document_id}/versions/{version_id}/rollback")
async def rollback_editor_version(editor_document_id: int, version_id: int, db: Session = Depends(get_db)):
    editor_doc = _get_editor_doc_or_404(db, editor_document_id)
    target = (
        db.query(EditorVersion)
        .filter(EditorVersion.editor_document_id == editor_document_id, EditorVersion.id == version_id)
        .first()
    )
    if not target:
        raise HTTPException(status_code=404, detail="version not found")

    new_version = add_editor_version(
        db,
        editor_document=editor_doc,
        html_content=target.html_content or "",
        trigger="rollback",
        note=f"rollback to v{target.version_no}",
    )
    return {
        "success": True,
        "message": f"rolled back to v{target.version_no}",
        "data": {
            "editor_document": _serialize_editor_doc(editor_doc),
            "version": _serialize_editor_version(new_version),
        },
    }


@router.post("/execute")
async def execute_doc_operation(req: DocOpRequest, db: Session = Depends(get_db)):
    if not req.instruction.strip():
        raise HTTPException(status_code=400, detail="instruction cannot be empty")
    if not req.html_content.strip():
        raise HTTPException(status_code=400, detail="html_content cannot be empty")

    editor_doc = _get_editor_doc_or_404(db, req.editor_document_id) if req.editor_document_id else None
    sanitized_html, embedded_asset_map = replace_embedded_asset_urls_with_placeholders(req.html_content)
    t0 = time.time()

    try:
        plan, execution_hint = await asyncio.to_thread(
            plan_doc_operation_with_execution_hint,
            req.instruction,
            sanitized_html,
            req.selection_text,
            DOC_OP_LLM_TIMEOUT_SECONDS,
            DOC_OP_LLM_MAX_RETRIES,
        )
        if execution_hint.run_async:
            task_id = uuid.uuid4().hex
            result_mode = resolve_doc_operation_result_mode(plan, req.instruction)
            now_iso = _utcnow_iso()
            async_user_hint = execution_hint.reason or plan.user_hint or "任务已转为后台处理。"
            initial_result_title = "英文翻译结果" if plan.semantic_action == "translate" else ""
            initial_result_html = (
                '<div class="doc-generated-summary">正在后台生成内容，完成后会自动显示在这里。</div>'
                if result_mode == "side_panel"
                else ""
            )
            initial_progress = _normalize_doc_op_progress({
                "phase": "queued",
                "message": async_user_hint,
                "completed_batches": 0,
                "total_batches": int(execution_hint.estimated_batches or 0),
                "completed_segments": 0,
                "total_segments": int(execution_hint.estimated_segments or 0),
                "cache_hits": 0,
                "cache_misses": 0,
                "llm_calls": 0,
                "percentage": 0.0,
                "elapsed_seconds": 0.0,
            })
            initial_result_html = (
                _build_doc_op_processing_placeholder(initial_progress, req.instruction)
                if result_mode == "side_panel"
                else ""
            )
            _store_doc_op_task(
                task_id,
                {
                    "id": task_id,
                    "status": "processing",
                    "instruction": req.instruction,
                    "route": plan.route,
                    "scope": plan.scope,
                    "parser_source": plan.parser_source,
                    "reason": plan.reason,
                    "user_hint": execution_hint.reason or plan.user_hint or "任务已转后台处理。",
                    "result_mode": result_mode,
                    "user_hint": async_user_hint,
                    "result_title": initial_result_title,
                    "result_html": initial_result_html,
                    "progress": initial_progress,
                    "result": None,
                    "error": "",
                    "created_at": now_iso,
                    "updated_at": now_iso,
                    "updated_ts": time.time(),
                },
            )
            worker = threading.Thread(
                target=_run_doc_op_task,
                kwargs={
                    "task_id": task_id,
                    "instruction": req.instruction,
                    "sanitized_html": sanitized_html,
                    "selection_text": req.selection_text,
                    "editor_document_id": req.editor_document_id,
                    "embedded_asset_map": embedded_asset_map,
                    "plan": plan,
                    "session_factory": sessionmaker(
                        autocommit=False,
                        autoflush=False,
                        bind=db.get_bind(),
                    ),
                },
                daemon=True,
            )
            worker.start()
            return {
                "success": True,
                "data": {
                    "status": "processing",
                    "job_id": task_id,
                    "instruction": req.instruction,
                    "editor_document_id": req.editor_document_id,
                    "route": plan.route,
                    "scope": plan.scope,
                    "parser_source": plan.parser_source,
                    "reason": plan.reason,
                    "user_hint": execution_hint.reason or plan.user_hint or "任务已转后台处理。",
                    "changed_blocks": 0,
                    "result_mode": result_mode,
                    "user_hint": async_user_hint,
                    "result_title": initial_result_title,
                    "result_html": initial_result_html,
                    "progress": initial_progress,
                },
            }
        result = await asyncio.to_thread(
            execute_doc_operation_plan,
            req.instruction,
            sanitized_html,
            req.selection_text,
            DOC_OP_LLM_TIMEOUT_SECONDS,
            DOC_OP_LLM_MAX_RETRIES,
            plan,
            db,
        )
        result_html = restore_embedded_asset_urls(result.html, embedded_asset_map)
        result_panel_html = restore_embedded_asset_urls(result.result_html, embedded_asset_map)
        duration = round(time.time() - t0, 2)

        db.add(
            OperationLog(
                event_type="doc_edit",
                document_name="在线编辑器",
                detail=f"{result.route}/{result.scope}: {req.instruction[:80]}",
                result_count=1,
                duration=duration,
                status="success",
            )
        )

        version_info = None
        if editor_doc and result.result_mode == "document":
            version = add_editor_version(
                db,
                editor_document=editor_doc,
                html_content=result_html,
                trigger="execute",
                note=req.instruction[:500],
            )
            version_info = _serialize_editor_version(version)
        else:
            db.commit()

        return {
            "success": True,
            "data": {
                "html": result_html,
                "instruction": req.instruction,
                "duration": duration,
                "editor_document_id": req.editor_document_id,
                "version": version_info,
                "route": result.route,
                "scope": result.scope,
                "parser_source": result.parser_source,
                "reason": result.reason,
                "user_hint": result.user_hint,
                "changed_blocks": result.changed_blocks,
                "result_mode": result.result_mode,
                "result_title": result.result_title,
                "result_html": result_panel_html,
            },
        }
    except DocOpRouteError as exc:
        detail = str(exc)
        duration = round(time.time() - t0, 2)
        db.add(
            OperationLog(
                event_type="doc_edit",
                document_name="在线编辑器",
                detail=f"rejected: {req.instruction[:80]} - {detail[:120]}",
                result_count=0,
                duration=duration,
                status="error",
            )
        )
        db.commit()
        raise HTTPException(status_code=400, detail=detail)
    except Exception as exc:
        logger.error("doc operation failed: %s", exc)
        db.add(
            OperationLog(
                event_type="doc_edit",
                document_name="在线编辑器",
                detail=f"failed: {req.instruction[:80]} - {str(exc)[:120]}",
                result_count=0,
                duration=round(time.time() - t0, 2),
                status="error",
            )
        )
        db.commit()
        raise HTTPException(status_code=500, detail=f"operation failed: {exc}")


@router.get("/jobs/{job_id}")
async def get_doc_operation_job(job_id: str):
    task = _get_doc_op_task(job_id)
    if not task:
        raise HTTPException(status_code=404, detail="doc operation job not found")
    return {"success": True, "data": task}


@router.get("/jobs/{job_id}/events")
async def stream_doc_operation_job(job_id: str):
    if not _get_doc_op_task(job_id):
        raise HTTPException(status_code=404, detail="doc operation job not found")

    async def event_stream():
        last_snapshot = ""
        last_keepalive = time.monotonic()
        yield "retry: 1500\n\n"
        while True:
            task = _get_doc_op_task(job_id)
            if not task:
                yield _build_doc_op_sse_event("error", {"detail": "doc operation job not found"})
                break

            snapshot = json.dumps(task, ensure_ascii=False, sort_keys=True)
            if snapshot != last_snapshot:
                last_snapshot = snapshot
                yield _build_doc_op_sse_event("update", task)

            if task.get("status") != "processing":
                break

            now = time.monotonic()
            if now - last_keepalive >= 5.0:
                last_keepalive = now
                yield ": keep-alive\n\n"

            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _import_editor_file(file: UploadFile, db: Session, requested_mode: str = "") -> Dict[str, Any]:
    original_name = str(file.filename or "").strip()
    file_ext = Path(original_name).suffix.lower()
    if file_ext not in {".docx", ".doc", ".txt", ".md", ".pdf"}:
        raise HTTPException(status_code=400, detail="unsupported file type for editor import")

    tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=file_ext or ".bin")
    tmp_path = tmp_file.name
    tmp_file.close()

    try:
        content = await file.read()
        with open(tmp_path, "wb") as handle:
            handle.write(content)

        html_content, source_format, default_mode, source_metadata, source_text = _build_editor_source_html(file_ext, tmp_path)
        editing_mode = (requested_mode or default_mode or detect_default_editing_mode(file_ext)).strip().lower()
        if not html_content.strip():
            html_content = "<p><br></p>"

        template_saved_path = ""
        source_file_path = ""
        if file_ext == ".docx":
            import shutil

            tpl_name = f"tpl_{int(time.time() * 1000)}_{Path(original_name).stem[:40]}.docx"
            template_saved_path = str(EDITOR_TEMPLATE_DIR / tpl_name)
            shutil.copy2(tmp_path, template_saved_path)
        else:
            source_file_path = save_editor_source_file(tmp_path, EDITOR_SOURCE_DIR, original_name)

        editor_doc = create_editor_document(
            db,
            title=original_name,
            source_filename=original_name,
            html_content=html_content,
            source_format=source_format,
            editing_mode=editing_mode,
            source_file_path=source_file_path,
            source_text=source_text,
            source_metadata=source_metadata,
            create_initial_version=True,
            trigger="import",
            note=f"import {original_name}",
        )
        if template_saved_path:
            editor_doc.template_docx_path = template_saved_path
            db.commit()
            db.refresh(editor_doc)

        return {
            "html": html_content,
            "filename": original_name,
            "editor_document_id": editor_doc.id,
            "editor_document": _serialize_editor_doc(editor_doc),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"import failed: {str(exc)}")
    finally:
        _cleanup_temp_file(tmp_path)


@router.post("/import-docx")
async def import_docx(file: UploadFile = File(...), db: Session = Depends(get_db)):
    data = await _import_editor_file(file, db)
    return {"success": True, "data": data}


@router.post("/import-file")
async def import_editor_file(
    file: UploadFile = File(...),
    mode: str = Form(""),
    db: Session = Depends(get_db),
):
    data = await _import_editor_file(file, db, requested_mode=mode)
    return {"success": True, "data": data}


@router.post("/export-docx")
async def export_docx(data: dict, db: Session = Depends(get_db)):
    req = ExportFileRequest(
        html=data.get("html", ""),
        filename=data.get("filename", ""),
        editor_document_id=data.get("editor_document_id"),
        target_format="docx",
        pdf_annotations=data.get("pdf_annotations"),
    )
    return await export_editor_file(req, db)


@router.post("/export-file")
async def export_editor_file(req: ExportFileRequest, db: Session = Depends(get_db)):
    html_content = req.html or ""
    if not html_content.strip():
        raise HTTPException(status_code=400, detail="empty content")

    editor_doc = _get_editor_doc_or_404(db, req.editor_document_id) if req.editor_document_id else None
    target_format = _infer_export_format(editor_doc, req.target_format or "")
    original_name = req.filename or (editor_doc.source_filename if editor_doc else "")
    tmp_path = ""
    extra_headers: Dict[str, str] = {}

    try:
        if target_format == "docx":
            filename = sanitize_docx_download_name(_normalize_editor_filename(original_name, "document", ".docx"))
            template_path = editor_doc.template_docx_path if editor_doc and editor_doc.template_docx_path else ""
            tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".docx")
            tmp_path = tmp_file.name
            tmp_file.close()
            write_semantic_html_to_docx(html_content, tmp_path, template_path=template_path)
            media_type = DOCX_MIME_TYPE
        elif target_format == "txt":
            filename = _normalize_editor_filename(original_name, "document", ".txt")
            tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".txt", mode="w", encoding="utf-8", newline="")
            tmp_path = tmp_file.name
            tmp_file.write(html_to_plain_text(html_content))
            tmp_file.close()
            media_type = "text/plain; charset=utf-8"
        elif target_format == "md":
            filename = _normalize_editor_filename(original_name, "document", ".md")
            markdown_content = serialize_html_to_markdown(html_content)
            if editor_doc and (editor_doc.editing_mode or "").lower() == "preserve" and (editor_doc.source_format or "").lower() == "md":
                patched = export_markdown_with_patch(html_content, editor_doc.source_text or "")
                markdown_content = patched["content"]
                extra_headers["X-Docfusion-Markdown-Preserve"] = "1" if patched.get("preserved") else "0"
                extra_headers["X-Docfusion-Markdown-Rewritten-Blocks"] = str(int(patched.get("rewritten_blocks", 0) or 0))
                extra_headers["X-Docfusion-Markdown-Preserved-Blocks"] = str(int(patched.get("preserved_blocks", 0) or 0))
                extra_headers["X-Docfusion-Markdown-Conflict-Count"] = str(int(patched.get("conflict_count", 0) or 0))
                if patched.get("conflicts"):
                    extra_headers["X-Docfusion-Markdown-Conflicts"] = _encode_notice_items(patched["conflicts"])
            tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".md", mode="w", encoding="utf-8", newline="")
            tmp_path = tmp_file.name
            tmp_file.write(markdown_content)
            tmp_file.close()
            media_type = "text/markdown; charset=utf-8"
        elif target_format == "pdf":
            filename = _normalize_editor_filename(original_name, "document", ".pdf")
            tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
            tmp_path = tmp_file.name
            tmp_file.close()
            if editor_doc and (editor_doc.source_format or "").lower() == "pdf" and (editor_doc.editing_mode or "").lower() == "preserve":
                source_path = editor_doc.source_file_path or ""
                if not source_path or not os.path.exists(source_path):
                    raise HTTPException(status_code=400, detail="original pdf source is unavailable")
                pdf_report = export_pdf_with_annotations(source_path, tmp_path, req.pdf_annotations or (editor_doc.source_metadata or {}).get("annotations") or [])
                extra_headers["X-Docfusion-Pdf-Applied"] = str(int(pdf_report.get("applied_count", 0) or 0))
                extra_headers["X-Docfusion-Pdf-Warning-Count"] = str(int(pdf_report.get("warning_count", 0) or 0))
                if pdf_report.get("warnings"):
                    extra_headers["X-Docfusion-Pdf-Warnings"] = _encode_notice_items(pdf_report["warnings"])
            else:
                export_editor_html_to_pdf(html_content, tmp_path, title=Path(filename).stem)
            media_type = "application/pdf"
        else:
            raise HTTPException(status_code=400, detail=f"unsupported export format: {target_format}")

        return FileResponse(
            tmp_path,
            media_type=media_type,
            filename=filename,
            headers=extra_headers,
            background=BackgroundTask(_cleanup_temp_file, tmp_path),
        )
    except HTTPException:
        _cleanup_temp_file(tmp_path)
        raise
    except Exception as exc:
        _cleanup_temp_file(tmp_path)
        raise HTTPException(status_code=500, detail=f"export failed: {str(exc)}")
