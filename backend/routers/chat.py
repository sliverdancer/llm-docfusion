"""
Chat APIs with multi-session support.
"""
from __future__ import annotations

import asyncio
import datetime
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import ChatHistory, ChatSession, Document, ExtractedData, get_db
from models import ChatRequest
from services.doc_operation_service import doc_operation_service
from services.llm_service import llm_service

router = APIRouter(prefix="/api/chat", tags=["chat"])
DEFAULT_SESSION_TITLE = "新对话"


def _build_session_title(message: str) -> str:
    content = str(message or "").strip()
    if not content:
        return DEFAULT_SESSION_TITLE
    return content[:40] + ("..." if len(content) > 40 else "")


def _touch_session(session: ChatSession) -> None:
    session.updated_at = datetime.datetime.utcnow()


@router.get("/sessions")
async def list_sessions(db: Session = Depends(get_db)):
    sessions = db.query(ChatSession).order_by(ChatSession.updated_at.desc(), ChatSession.id.desc()).all()
    return {
        "success": True,
        "data": [
            {
                "id": s.id,
                "title": s.title,
                "created_at": s.created_at.isoformat() if s.created_at else "",
                "updated_at": s.updated_at.isoformat() if s.updated_at else "",
            }
            for s in sessions
        ],
    }


@router.post("/sessions")
async def create_session(db: Session = Depends(get_db)):
    session = ChatSession(title=DEFAULT_SESSION_TITLE)
    db.add(session)
    db.commit()
    db.refresh(session)
    return {
        "success": True,
        "data": {
            "id": session.id,
            "title": session.title,
            "created_at": session.created_at.isoformat() if session.created_at else "",
            "updated_at": session.updated_at.isoformat() if session.updated_at else "",
        },
    }


class RenameRequest(BaseModel):
    title: str


@router.put("/sessions/{session_id}")
async def rename_session(session_id: int, req: RenameRequest, db: Session = Depends(get_db)):
    session = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="会话不存在")
    title = str(req.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="会话标题不能为空")
    session.title = title
    _touch_session(session)
    db.commit()
    return {"success": True, "message": "renamed"}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: int, db: Session = Depends(get_db)):
    db.query(ChatHistory).filter(ChatHistory.session_id == session_id).delete()
    db.query(ChatSession).filter(ChatSession.id == session_id).delete()
    db.commit()
    return {"success": True, "message": "deleted"}


import re as _re
import logging as _logging

_chat_log = _logging.getLogger("chat.context")


# ---------------------------------------------------------------------------
# Query classification — determines context budget and retrieval strategy
#
# Uses structural patterns (interrogative grammar) rather than hardcoded
# keyword lists to avoid overfitting.  The classifier detects:
#   - Precise: questions asking for specific values (interrogative pronouns)
#   - Summary: requests for aggregation / comparison / overview
#   - General: everything else
# ---------------------------------------------------------------------------

# Interrogative patterns that indicate a precise, fact-seeking question.
# These match Chinese interrogative structures (疑问代词/疑问句式) rather
# than specific domain vocabulary, so they generalize across topics.
_PRECISE_PATTERN = _re.compile(
    r"多少|几[个只条项年月天次]"     # "how many" patterns
    r"|是什么|是谁|哪[个些里年种类]"  # "what/who/which" patterns
    r"|有没有|是否|能否"              # yes/no questions
    r"|多[大高长远重]"               # "how big/tall/long" patterns
    r"|第几|排名"                    # ordinal questions
)

# Structural patterns indicating a summary / overview / comparison request.
_SUMMARY_PATTERN = _re.compile(
    r"总结|概[述括要]|汇总"          # summarization verbs
    r"|对比|比较|区别|差异"          # comparison verbs
    r"|趋势|变化|走势|演变"          # trend analysis
    r"|整体|全[部面局]|所有"         # scope indicators
    r"|列[出举]|罗列|盘点"           # enumeration verbs
)


def _classify_query_type(message: str) -> str:
    """Classify user query to determine context budget.

    Uses structural pattern matching on Chinese interrogative grammar
    rather than hardcoded domain keywords to avoid overfitting.

    Returns:
        'precise'  — specific data lookup  → small, focused context
        'summary'  — overview / comparison → large, broad context
        'general'  — default
    """
    msg = str(message or "")
    if _PRECISE_PATTERN.search(msg):
        return "precise"
    if _SUMMARY_PATTERN.search(msg):
        return "summary"
    return "general"


_QUERY_BUDGETS = {
    "precise": {"extracted_limit": 800, "text_budget": 20000, "per_doc_limit": 6000},
    "general": {"extracted_limit": 1000, "text_budget": 30000, "per_doc_limit": 6000},
    "summary": {"extracted_limit": 1500, "text_budget": 45000, "per_doc_limit": 8000},
}


# ---------------------------------------------------------------------------
# Full-text search for extracted data
#
# Uses SQL LIKE for reliable Chinese text matching.  FTS5 trigram's external-
# content mode has compatibility issues with Chinese text on SQLite 3.39.x,
# so we use direct LIKE queries which perform well enough at ~125ms for 132K
# rows.  If the dataset grows beyond 500K rows, consider upgrading SQLite
# and re-enabling FTS5 trigram.
# ---------------------------------------------------------------------------

_sa_text = __import__("sqlalchemy").text


def _fts5_search(db: Session, query: str, limit: int = 500) -> list[int]:
    """Search extracted data by matching query tokens against field names/values.

    Splits the query into meaningful tokens (Chinese word groups and
    alphanumeric sequences) and searches via SQL LIKE.  Returns matching
    extracted_data IDs ordered by match quality.
    """
    if not query or not query.strip():
        return []

    tokens = _re.findall(r"[\u4e00-\u9fff]+|[a-zA-Z0-9]+", query)
    if not tokens:
        return []
    tokens = tokens[:8]  # cap to avoid excessive query complexity

    # Build LIKE clauses — each token matches against any column
    like_clauses = []
    params: dict = {}
    for i, t in enumerate(tokens):
        p = f"t{i}"
        like_clauses.append(
            f"(field_name LIKE :{p} OR field_value LIKE :{p} OR category LIKE :{p})"
        )
        params[p] = f"%{t}%"

    # Order results: rows matching more tokens first
    # Use a simple scoring expression: count how many tokens matched
    score_parts = []
    for i, t in enumerate(tokens):
        p = f"t{i}"
        score_parts.append(
            f"(CASE WHEN field_name LIKE :{p} OR field_value LIKE :{p} THEN 1 ELSE 0 END)"
        )
    score_expr = " + ".join(score_parts) if score_parts else "0"

    where = " OR ".join(like_clauses)
    params["lim"] = limit

    try:
        rows = db.execute(
            _sa_text(
                f"SELECT id FROM extracted_data "
                f"WHERE ({where}) "
                f"ORDER BY ({score_expr}) DESC "
                f"LIMIT :lim"
            ),
            params,
        )
        return [row[0] for row in rows]
    except Exception as exc:
        _chat_log.debug("Text search failed: %s", exc)
        return []


# ---------------------------------------------------------------------------
# Sliding window — extract most relevant text chunks from a document
# ---------------------------------------------------------------------------

def _extract_relevant_chunks(
    text: str, keywords: list[str], chunk_size: int = 2000, max_chunks: int = 4
) -> str:
    """Extract the most relevant text segments from a document.

    Instead of taking head+tail (which loses middle content), this splits
    the document into overlapping paragraphs, scores each by keyword density,
    and selects the top-K segments while preserving their original order.
    """
    if not text:
        return ""
    if len(text) <= chunk_size * max_chunks:
        return text  # short enough to include entirely

    if not keywords:
        # No keywords — take head + tail + a middle sample
        third = chunk_size * max_chunks // 3
        return text[:third] + "\n...\n" + text[len(text) // 2 - third // 2:len(text) // 2 + third // 2] + "\n...\n" + text[-third:]

    # Split into paragraphs and score by keyword density
    paragraphs = text.split("\n")
    scored: list[tuple[int, int, str]] = []
    for idx, para in enumerate(paragraphs):
        if not para.strip():
            continue
        score = sum(1 for kw in keywords if kw in para)
        scored.append((score, idx, para))

    # Sort by score descending, take top paragraphs
    scored.sort(key=lambda x: (-x[0], x[1]))
    budget = chunk_size * max_chunks
    selected: list[tuple[int, str]] = []
    used = 0
    for score, idx, para in scored:
        if used + len(para) > budget:
            if used > budget * 0.3:
                break
            para = para[:budget - used]
        selected.append((idx, para))
        used += len(para)

    # Restore original order for coherence
    selected.sort(key=lambda x: x[0])

    # Add ellipsis markers between non-adjacent paragraphs
    parts: list[str] = []
    prev_idx = -2
    for idx, para in selected:
        if idx > prev_idx + 1 and parts:
            parts.append("…")
        parts.append(para)
        prev_idx = idx

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Deduplication — merge identical field_name entries from same document
# ---------------------------------------------------------------------------

def _dedup_extracted_rows(rows: list) -> list:
    """Remove duplicate extracted data rows (same doc + field_name + value)."""
    seen: set[tuple] = set()
    result = []
    for ed in rows:
        key = (ed.document_id, ed.field_name, ed.field_value)
        if key not in seen:
            seen.add(key)
            result.append(ed)
    return result


# ---------------------------------------------------------------------------
# Merge template-oriented pairs (指标名称 + 数値 → single semantic line)
#
# The extraction pipeline stores data from narrative documents in a split
# format:  [模板定向] 指标名称: 全国共有社会组织
#          [模板定向] 数值: 90.2 万个
# This makes it impossible for the LLM to correlate names with values.
# We merge these pairs into:  全国共有社会组织: 90.2 万个
# ---------------------------------------------------------------------------

_TEMPLATE_CATEGORY = "模板定向"
_INDICATOR_FIELD = "指标名称"
_VALUE_FIELD = "数值"


def _merge_template_pairs(rows: list) -> list[str]:
    """Format extracted data rows for LLM context, merging template pairs.

    For '模板定向' category rows, merges adjacent '指标名称' + '数值' pairs
    into a single line like '指标名: 数值'.  Non-template rows are
    formatted normally.

    Returns a list of formatted context lines.
    """
    lines: list[str] = []
    i = 0
    while i < len(rows):
        ed = rows[i]
        cat = ed.category or ""

        # Check if this is a template indicator name followed by a value
        if (
            cat.startswith(_TEMPLATE_CATEGORY)
            and ed.field_name == _INDICATOR_FIELD
            and i + 1 < len(rows)
        ):
            next_ed = rows[i + 1]
            next_cat = next_ed.category or ""
            if (
                next_cat.startswith(_TEMPLATE_CATEGORY)
                and next_ed.field_name == _VALUE_FIELD
                and next_ed.document_id == ed.document_id
            ):
                # Merge: use the indicator name as field, value as value
                indicator = ed.field_value or ""
                value = next_ed.field_value or ""
                lines.append(f"{indicator}: {value}")
                i += 2
                continue

        # Also handle standalone 模板定向 rows with generic field names
        if cat.startswith(_TEMPLATE_CATEGORY) and ed.field_name in (_INDICATOR_FIELD, _VALUE_FIELD):
            # Standalone indicator or value — output as-is with value
            lines.append(f"[{cat}] {ed.field_value}")
            i += 1
            continue

        # Normal row
        lines.append(f"[{cat}] {ed.field_name}: {ed.field_value}")
        i += 1

    return lines


# ---------------------------------------------------------------------------
# Main context builder — orchestrates all Plan A improvements
# ---------------------------------------------------------------------------

def _build_doc_context(db: Session, user_message: str = "") -> str:
    """Build document context for chat with Plan A optimizations.

    Improvements over the original:
    1. FTS5 full-text search for extracted data (replaces keyword counting)
    2. Sliding-window document extraction (replaces head/tail truncation)
    3. Dynamic context budget based on query type classification
    4. Extracted data deduplication
    5. Template pair merging (指標名称 + 数値 → single semantic line)
    """

    msg = str(user_message or "").strip()
    query_type = _classify_query_type(msg)
    budgets = _QUERY_BUDGETS[query_type]

    # ── Fetch all current documents ──
    docs = (
        db.query(Document)
        .filter(Document.is_current == True)  # noqa: E712
        .order_by(Document.created_at.desc())
        .all()
    )

    # ── Extract search keywords from user message ──
    keywords: list[str] = []
    if msg:
        # Strategy 1: Match document names mentioned in the query
        for d in docs:
            base_name = os.path.splitext(d.filename)[0]
            if base_name and base_name in msg:
                keywords.append(base_name)

        # Strategy 2: Match known field names / categories from extracted data
        known_terms: set[str] = set()
        sample_fields = (
            db.query(ExtractedData.field_name, ExtractedData.category)
            .join(Document, ExtractedData.document_id == Document.id)
            .filter(Document.is_current == True)  # noqa: E712
            .distinct()
            .limit(500)
            .all()
        )
        for fname, cat in sample_fields:
            if fname and len(fname) >= 2:
                known_terms.add(fname.strip())
            if cat and len(cat) >= 2:
                known_terms.add(cat.strip())
        for term in known_terms:
            if term in msg:
                keywords.append(term)

    def _relevance(text: str) -> int:
        if not keywords or not text:
            return 0
        return sum(1 for kw in keywords if kw in text)

    # ── Extracted data: FTS5 search + keyword fallback + dedup ──
    fts_ids = _fts5_search(db, msg, limit=budgets["extracted_limit"] * 2) if msg else []

    if fts_ids:
        # Fetch FTS-matched rows (high relevance)
        fts_rows = (
            db.query(ExtractedData)
            .filter(ExtractedData.id.in_(fts_ids))
            .all()
        )
        # Preserve FTS rank order
        id_order = {rid: i for i, rid in enumerate(fts_ids)}
        fts_rows.sort(key=lambda ed: id_order.get(ed.id, 99999))
        extracted_rows = fts_rows
    else:
        # Fallback: fetch all and sort by keyword relevance
        extracted_rows = (
            db.query(ExtractedData)
            .join(Document, ExtractedData.document_id == Document.id)
            .filter(Document.is_current == True)  # noqa: E712
            .limit(2000)
            .all()
        )
        if keywords:
            extracted_rows.sort(
                key=lambda ed: _relevance(
                    f"{ed.category} {ed.field_name} {ed.field_value}"
                ),
                reverse=True,
            )

    # Filter low-confidence + dedup + merge template pairs
    extracted_rows = [
        ed for ed in extracted_rows
        if (ed.confidence or 1.0) >= 0.5
    ]
    extracted_rows = _dedup_extracted_rows(extracted_rows)

    extracted_context = "\n".join(
        _merge_template_pairs(extracted_rows[:budgets["extracted_limit"]])
    )


    # ── Document list ──
    doc_lines = []
    for d in docs:
        file_size_str = ""
        size = d.file_size or (os.path.getsize(d.file_path) if d.file_path and os.path.exists(d.file_path) else 0)
        if size >= 1024 * 1024:
            file_size_str = f", size: {size / 1024 / 1024:.1f}MB"
        elif size >= 1024:
            file_size_str = f", size: {size / 1024:.1f}KB"
        elif size > 0:
            file_size_str = f", size: {size}B"
        text_len_str = f", text: {len(d.text_content)} chars" if d.text_content else ""
        doc_lines.append(f"- {d.filename} ({d.file_type}, {d.status}{file_size_str}{text_len_str})")

    # ── Raw texts: sliding window extraction ──
    if keywords:
        docs_sorted = sorted(
            docs,
            key=lambda d: _relevance(d.filename),
            reverse=True,
        )
    else:
        docs_sorted = docs

    doc_texts = []
    text_budget = budgets["text_budget"]
    per_doc_limit = budgets["per_doc_limit"]
    used = 0
    for d in docs_sorted:
        if d.status != "extracted" or not d.text_content:
            continue
        remain = text_budget - used
        if remain <= 0:
            break
        effective_limit = min(per_doc_limit, remain)
        chunk = _extract_relevant_chunks(
            d.text_content, keywords,
            chunk_size=effective_limit // 2,
            max_chunks=2,
        )
        if len(chunk) > remain:
            chunk = chunk[:remain]
        doc_texts.append(f"【{d.filename}】\n{chunk}")
        used += len(chunk)

    context = "已上传文档:\n" + "\n".join(doc_lines) + "\n\n提取数据:\n" + extracted_context
    if doc_texts:
        context += "\n\n文档原文:\n" + "\n\n---\n\n".join(doc_texts)
    return context



@router.post("")
async def chat(request: ChatRequest, db: Session = Depends(get_db)):
    user_message = request.message
    session_id = request.session_id
    session = None
    should_autoname = False

    if not session_id:
        session = ChatSession(title=_build_session_title(user_message))
        db.add(session)
        db.commit()
        db.refresh(session)
        session_id = session.id
    else:
        session = db.query(ChatSession).filter(ChatSession.id == session_id).first()
        if not session:
            raise HTTPException(status_code=404, detail="会话不存在")
        has_existing_history = (
            db.query(ChatHistory.id)
            .filter(ChatHistory.session_id == session_id)
            .first()
            is not None
        )
        should_autoname = session.title == DEFAULT_SESSION_TITLE and not has_existing_history
        _touch_session(session)

    # Always persist the user message first so it isn't lost on failure
    db.add(ChatHistory(session_id=session_id, role="user", content=user_message))

    try:
        context = _build_doc_context(db, user_message=user_message)
        history_records = (
            db.query(ChatHistory)
            .filter(ChatHistory.session_id == session_id)
            .order_by(ChatHistory.created_at.desc())
            .limit(20)
            .all()
        )
        history = [{"role": h.role, "content": h.content} for h in reversed(history_records)]

        response = await asyncio.to_thread(llm_service.chat, user_message, history, context)
    except Exception as exc:
        response = f"⚠️ 抱歉，AI 服务暂时不可用，请稍后重试。\n\n错误信息：{exc}"

    db.add(ChatHistory(session_id=session_id, role="assistant", content=response))
    if session:
        _touch_session(session)
        if should_autoname:
            session.title = _build_session_title(user_message)
    db.commit()

    return {"success": True, "data": {"role": "assistant", "content": response, "session_id": session_id}}


@router.get("/history")
async def get_chat_history(session_id: Optional[int] = None, db: Session = Depends(get_db)):
    query = db.query(ChatHistory)
    if session_id:
        query = query.filter(ChatHistory.session_id == session_id)
    records = query.order_by(ChatHistory.created_at.desc(), ChatHistory.id.desc()).limit(100).all()
    records.reverse()
    return {
        "success": True,
        "data": [
            {"role": h.role, "content": h.content, "created_at": h.created_at.isoformat() if h.created_at else ""}
            for h in records
        ],
    }


@router.delete("/history")
async def clear_chat_history(session_id: Optional[int] = None, db: Session = Depends(get_db)):
    query = db.query(ChatHistory)
    if session_id:
        query = query.filter(ChatHistory.session_id == session_id)
    query.delete()
    if session_id:
        session = db.query(ChatSession).filter(ChatSession.id == session_id).first()
        if session:
            _touch_session(session)
    db.commit()
    return {"success": True, "message": "cleared"}


@router.post("/document-operation")
async def document_operation(request: ChatRequest, document_id: int = None, db: Session = Depends(get_db)):
    result = doc_operation_service.execute_operation(db, request.message, document_id)
    return {"success": True, "data": result}
