"""
Dedicated document translation pipeline with progress reporting and translation memory.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import html as html_module
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from database import TranslationMemory
from services.llm_service import llm_service

logger = logging.getLogger(__name__)

TRANSLATE_BATCH_INPUT_CHARS = 2200
TRANSLATE_SEGMENT_MAX_CHARS = 900
TRANSLATE_BATCH_MAX_SEGMENTS = 12
TRANSLATE_MAX_WORKERS = 4
TRANSLATE_FAST_TIMEOUT_SECONDS = 15.0

_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_CACHE_KEY_SEPARATOR = "\u241f"


@dataclass
class TranslationBlock:
    index: int
    tag: str
    text: str
    table_rows: List[str] = field(default_factory=list)


@dataclass
class TranslationPanelResult:
    title: str
    html: str
    stats: Dict[str, Any] = field(default_factory=dict)


def normalize_space(value: object) -> str:
    text = str(value or "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def split_text_for_translation(text: str, max_chars: int = TRANSLATE_SEGMENT_MAX_CHARS) -> List[str]:
    normalized = normalize_space(text)
    if not normalized:
        return []
    if len(normalized) <= max_chars:
        return [normalized]

    sentences = [
        chunk.strip()
        for chunk in re.split(r"(?<=[。！？；;.!?])\s*", normalized)
        if chunk and chunk.strip()
    ]
    if not sentences:
        sentences = [normalized]

    chunks: List[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                chunks.append(current.strip())
                current = ""
            start = 0
            while start < len(sentence):
                piece = sentence[start:start + max_chars].strip()
                if piece:
                    chunks.append(piece)
                start += max_chars
            continue
        candidate = f"{current} {sentence}".strip() if current else sentence
        if current and len(candidate) > max_chars:
            chunks.append(current.strip())
            current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current.strip())
    return [chunk for chunk in chunks if chunk]


def build_translation_segments(
    blocks: List[TranslationBlock],
    target_indexes: List[int],
) -> List[Dict[str, object]]:
    segments: List[Dict[str, object]] = []
    for index in target_indexes:
        if not (0 <= index < len(blocks)):
            continue
        block = blocks[index]
        pieces: List[str] = []
        if block.table_rows:
            for row_text in block.table_rows:
                pieces.extend(split_text_for_translation(row_text, TRANSLATE_SEGMENT_MAX_CHARS))
        else:
            pieces.extend(split_text_for_translation(block.text, TRANSLATE_SEGMENT_MAX_CHARS))
        for piece_index, piece_text in enumerate(pieces):
            segments.append(
                {
                    "id": f"{index}-{piece_index}",
                    "block_index": index,
                    "tag": block.tag if block.tag in _HEADING_TAGS else "p",
                    "text": piece_text,
                }
            )
    return segments


def build_translation_batches(segments: List[Dict[str, object]]) -> List[List[Dict[str, object]]]:
    batches: List[List[Dict[str, object]]] = []
    current: List[Dict[str, object]] = []
    current_chars = 0

    for segment in segments:
        text = str(segment.get("text", "") or "")
        candidate_chars = current_chars + len(text)
        if current and (
            candidate_chars > TRANSLATE_BATCH_INPUT_CHARS or len(current) >= TRANSLATE_BATCH_MAX_SEGMENTS
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(segment)
        current_chars += len(text)

    if current:
        batches.append(current)
    return batches


def translate_segments_in_batches(
    instruction: str,
    selection_text: str,
    segments: List[Dict[str, object]],
    timeout_seconds: float,
    max_retries: int,
    session_factory=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, str]:
    translated, _ = _translate_segments_in_batches_with_state(
        instruction=instruction,
        selection_text=selection_text,
        segments=segments,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        session_factory=session_factory,
        progress_callback=progress_callback,
    )
    return translated


def translate_blocks_to_panel(
    instruction: str,
    selection_text: str,
    blocks: List[TranslationBlock],
    target_indexes: List[int],
    timeout_seconds: float,
    max_retries: int,
    session_factory=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> TranslationPanelResult:
    segments = build_translation_segments(blocks, target_indexes)
    if not segments:
        raise ValueError("未找到可翻译的文本内容。")

    title = "英文翻译结果（选中内容）" if selection_text.strip() else "英文翻译结果"

    def emit_panel_progress(progress: Dict[str, Any]) -> None:
        if not progress_callback:
            return
        preview_html = _render_translation_panel_html(
            blocks=blocks,
            target_indexes=target_indexes,
            segments=segments,
            translated_map=progress.get("translated_map", {}),
            selection_text=selection_text,
            in_progress=progress.get("phase") != "completed",
            progress=progress,
        )
        payload = dict(progress)
        payload["result_title"] = title
        payload["result_html"] = preview_html
        progress_callback(payload)

    translated_map, final_state = _translate_segments_in_batches_with_state(
        instruction=instruction,
        selection_text=selection_text,
        segments=segments,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        session_factory=session_factory,
        progress_callback=emit_panel_progress if progress_callback else None,
    )

    html = _render_translation_panel_html(
        blocks=blocks,
        target_indexes=target_indexes,
        segments=segments,
        translated_map=translated_map,
        selection_text=selection_text,
        in_progress=False,
        progress=final_state,
    )
    return TranslationPanelResult(title=title, html=html, stats=final_state)


def _translate_segments_in_batches_with_state(
    instruction: str,
    selection_text: str,
    segments: List[Dict[str, object]],
    timeout_seconds: float,
    max_retries: int,
    session_factory=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    translated: Dict[str, str] = {}
    instruction_variant = _normalize_instruction_variant(instruction)
    model_name = str(getattr(llm_service, "extract_model", "") or "fast-translation-model")
    cached_map = _load_cached_translations(
        session_factory=session_factory,
        segments=segments,
        instruction_variant=instruction_variant,
        model_name=model_name,
    )
    translated.update(cached_map)

    uncached_segments = [segment for segment in segments if str(segment["id"]) not in translated]
    batches = build_translation_batches(uncached_segments)
    final_state: Dict[str, Any] = {
        "phase": "dispatching" if batches else "completed",
        "message": "",
        "completed_batches": 0,
        "total_batches": len(batches),
        "completed_segments": len(translated),
        "total_segments": len(segments),
        "cache_hits": len(cached_map),
        "cache_misses": max(0, len(segments) - len(cached_map)),
        "llm_calls": 0,
        "percentage": _compute_progress_ratio(len(translated), len(segments), phase="dispatching" if batches else "completed"),
        "translated_map": dict(translated),
    }

    def emit(phase: str, message: str) -> None:
        final_state["phase"] = phase
        final_state["message"] = message
        final_state["percentage"] = _compute_progress_ratio(
            int(final_state["completed_segments"]),
            int(final_state["total_segments"]),
            phase=phase,
        )
        final_state["translated_map"] = dict(translated)
        if progress_callback:
            progress_callback(dict(final_state))

    if cached_map:
        emit(
            "dispatching" if batches else "completed",
            _format_progress_message(
                final_state,
                in_progress=bool(batches),
                phase="dispatching" if batches else "completed",
            ),
        )
    elif progress_callback:
        emit(
            "dispatching" if batches else "completed",
            _format_progress_message(
                final_state,
                in_progress=bool(batches),
                phase="dispatching" if batches else "completed",
            ),
        )

    if not batches:
        final_state["phase"] = "completed"
        final_state["message"] = _format_progress_message(final_state, in_progress=False, phase="completed")
        final_state["translated_map"] = dict(translated)
        return translated, dict(final_state)

    segment_lookup = {str(segment["id"]): segment for segment in segments}
    max_workers = min(TRANSLATE_MAX_WORKERS, len(batches))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_translate_batch, batch, instruction, selection_text, timeout_seconds, max_retries) for batch in batches]
        for future in concurrent.futures.as_completed(futures):
            batch_result, llm_calls = future.result()
            translated.update(batch_result)
            final_state["completed_batches"] = int(final_state["completed_batches"]) + 1
            final_state["completed_segments"] = len(translated)
            final_state["llm_calls"] = int(final_state["llm_calls"]) + int(llm_calls)
            _store_cached_translations(
                session_factory=session_factory,
                translated_map=batch_result,
                segment_lookup=segment_lookup,
                instruction_variant=instruction_variant,
                model_name=model_name,
            )
            emit("translating", _format_progress_message(final_state, in_progress=True, phase="translating"))

    missing = [str(segment["id"]) for segment in segments if str(segment["id"]) not in translated]
    if missing:
        logger.warning("translation still missing item ids after batch execution: %s", ", ".join(missing))
        raise ValueError("AI 未返回完整译文，请重试。")

    final_state["phase"] = "completed"
    final_state["completed_segments"] = len(translated)
    final_state["percentage"] = 1.0
    final_state["message"] = _format_progress_message(final_state, in_progress=False, phase="completed")
    final_state["translated_map"] = dict(translated)
    if progress_callback:
        progress_callback(dict(final_state))
    return translated, dict(final_state)


def _translate_batch(
    batch_segments: List[Dict[str, object]],
    instruction: str,
    selection_text: str,
    timeout_seconds: float,
    max_retries: int,
) -> Tuple[Dict[str, str], int]:
    call_count = 0

    def request(batch_items: List[Dict[str, object]]) -> Dict[str, str]:
        nonlocal call_count
        call_count += 1
        payload = [{"id": str(segment["id"]), "text": str(segment["text"] or "")} for segment in batch_items]
        return llm_service.translate_items(
            items=payload,
            instruction=instruction,
            selection_text=selection_text,
            timeout_seconds=min(timeout_seconds, TRANSLATE_FAST_TIMEOUT_SECONDS),
            max_retries=max_retries,
        )

    try:
        batch_result = request(batch_segments)
    except Exception as exc:
        logger.warning(
            "translation batch request failed for %s items; retrying smaller chunks: %s",
            len(batch_segments),
            exc,
        )
        if len(batch_segments) > 1:
            midpoint = max(1, len(batch_segments) // 2)
            left_result, left_calls = _translate_batch(
                batch_segments[:midpoint],
                instruction,
                selection_text,
                timeout_seconds,
                max_retries,
            )
            right_result, right_calls = _translate_batch(
                batch_segments[midpoint:],
                instruction,
                selection_text,
                timeout_seconds,
                max_retries,
            )
            merged = dict(left_result)
            merged.update(right_result)
            return merged, call_count + left_calls + right_calls
        raise ValueError("AI 翻译请求超时，请重试或缩小范围。") from exc

    missing_segments = [segment for segment in batch_segments if str(segment["id"]) not in batch_result]
    if not missing_segments:
        return batch_result, call_count

    logger.warning(
        "translation batch missing %s/%s items; retrying smaller chunks",
        len(missing_segments),
        len(batch_segments),
    )

    if len(missing_segments) == len(batch_segments) and len(batch_segments) > 1:
        midpoint = max(1, len(batch_segments) // 2)
        left_result, left_calls = _translate_batch(
            batch_segments[:midpoint],
            instruction,
            selection_text,
            timeout_seconds,
            max_retries,
        )
        right_result, right_calls = _translate_batch(
            batch_segments[midpoint:],
            instruction,
            selection_text,
            timeout_seconds,
            max_retries,
        )
        merged = dict(left_result)
        merged.update(right_result)
        return merged, call_count + left_calls + right_calls

    if missing_segments:
        try:
            repaired = request(missing_segments)
            batch_result.update(repaired)
            missing_segments = [segment for segment in missing_segments if str(segment["id"]) not in batch_result]
        except Exception as exc:
            logger.warning(
                "translation repair request failed for %s items; falling back to per-item retry: %s",
                len(missing_segments),
                exc,
            )

    for segment in missing_segments:
        try:
            single_result = request([segment])
            batch_result.update(single_result)
        except Exception as exc:
            logger.warning(
                "single-segment translation retry failed for %s: %s",
                segment.get("id"),
                exc,
            )

    missing = [str(segment["id"]) for segment in batch_segments if str(segment["id"]) not in batch_result]
    if missing:
        logger.warning("translation still missing item ids: %s", ", ".join(missing))
        raise ValueError("AI 未返回完整译文，请重试。")
    return batch_result, call_count


def _normalize_instruction_variant(instruction: str) -> str:
    return normalize_space(instruction).lower()[:240]


def _build_cache_key(
    text: str,
    instruction_variant: str,
    model_name: str,
    source_lang: str = "zh",
    target_lang: str = "en",
) -> str:
    raw = _CACHE_KEY_SEPARATOR.join(
        [
            source_lang,
            target_lang,
            model_name.strip(),
            instruction_variant.strip(),
            normalize_space(text),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()


def _load_cached_translations(
    session_factory,
    segments: List[Dict[str, object]],
    instruction_variant: str,
    model_name: str,
) -> Dict[str, str]:
    if not session_factory or not segments:
        return {}

    key_by_id = {
        str(segment["id"]): _build_cache_key(
            str(segment.get("text", "") or ""),
            instruction_variant=instruction_variant,
            model_name=model_name,
        )
        for segment in segments
    }
    db, should_close = _open_translation_session(session_factory)
    try:
        if db is None:
            return {}
        rows = db.query(TranslationMemory).filter(TranslationMemory.cache_key.in_(list(key_by_id.values()))).all()
        row_by_key = {str(row.cache_key): row for row in rows}
        cached: Dict[str, str] = {}
        changed = False
        for segment_id, cache_key in key_by_id.items():
            row = row_by_key.get(cache_key)
            if row and normalize_space(row.translated_text):
                cached[segment_id] = normalize_space(row.translated_text)
                row.hit_count = int(row.hit_count or 0) + 1
                changed = True
        if changed:
            if should_close:
                db.commit()
            else:
                db.flush()
        return cached
    except Exception as exc:
        logger.warning("translation memory lookup failed: %s", exc)
        if db is not None and should_close:
            db.rollback()
        return {}
    finally:
        if db is not None and should_close:
            db.close()


def _store_cached_translations(
    session_factory,
    translated_map: Dict[str, str],
    segment_lookup: Dict[str, Dict[str, object]],
    instruction_variant: str,
    model_name: str,
) -> None:
    if not session_factory or not translated_map:
        return

    cache_payloads_by_key: Dict[str, Dict[str, str]] = {}
    for segment_id, translation in translated_map.items():
        segment = segment_lookup.get(segment_id)
        if not segment:
            continue
        source_text = str(segment.get("text", "") or "")
        if not normalize_space(source_text) or not normalize_space(translation):
            continue
        cache_key = _build_cache_key(
            source_text,
            instruction_variant=instruction_variant,
            model_name=model_name,
        )
        cache_payloads_by_key[cache_key] = {
            "cache_key": cache_key,
            "source_text": source_text,
            "translated_text": normalize_space(translation),
        }
    cache_payloads = list(cache_payloads_by_key.values())
    if not cache_payloads:
        return

    db, should_close = _open_translation_session(session_factory)
    try:
        if db is None:
            return
        existing_rows = (
            db.query(TranslationMemory)
            .filter(TranslationMemory.cache_key.in_([item["cache_key"] for item in cache_payloads]))
            .all()
        )
        existing_by_key = {str(row.cache_key): row for row in existing_rows}
        for item in cache_payloads:
            existing = existing_by_key.get(item["cache_key"])
            if existing:
                existing.source_text = item["source_text"]
                existing.translated_text = item["translated_text"]
                existing.model_name = model_name
                existing.instruction_variant = instruction_variant
                continue
            db.add(
                TranslationMemory(
                    cache_key=item["cache_key"],
                    source_lang="zh",
                    target_lang="en",
                    instruction_variant=instruction_variant,
                    model_name=model_name,
                    source_text=item["source_text"],
                    translated_text=item["translated_text"],
                    hit_count=0,
                )
            )
        if should_close:
            db.commit()
        else:
            db.flush()
    except Exception as exc:
        logger.warning("translation memory write failed: %s", exc)
        if db is not None and should_close:
            db.rollback()
    finally:
        if db is not None and should_close:
            db.close()


def _open_translation_session(session_factory) -> Tuple[Optional[Session], bool]:
    if session_factory is None:
        return None, False
    if isinstance(session_factory, Session):
        return session_factory, False
    return session_factory(), True


def _render_translation_panel_html(
    blocks: List[TranslationBlock],
    target_indexes: List[int],
    segments: List[Dict[str, object]],
    translated_map: Dict[str, str],
    selection_text: str,
    in_progress: bool,
    progress: Dict[str, Any],
) -> str:
    grouped_segments: Dict[int, List[Dict[str, object]]] = {}
    for segment in segments:
        grouped_segments.setdefault(int(segment["block_index"]), []).append(segment)

    translated_blocks: List[str] = []
    for index in target_indexes:
        block_segments = grouped_segments.get(index, [])
        if not block_segments:
            continue
        translated_parts = []
        for segment in block_segments:
            translated = normalize_space(translated_map.get(str(segment["id"]), ""))
            if translated:
                translated_parts.append(translated)
        combined = " ".join(translated_parts).strip()
        if not combined:
            continue
        tag = blocks[index].tag if blocks[index].tag in _HEADING_TAGS else "p"
        translated_blocks.append(f"<{tag}>{html_module.escape(combined)}</{tag}>")

    summary = _build_summary_html(progress=progress, selection_text=selection_text, in_progress=in_progress)
    if not translated_blocks:
        return summary
    body_class = "doc-generated-translation is-partial" if in_progress else "doc-generated-translation"
    body = f'<div class="{body_class}">{"".join(translated_blocks)}</div>'
    return summary + body


def _build_summary_html(progress: Dict[str, Any], selection_text: str, in_progress: bool) -> str:
    if in_progress:
        message = progress.get("message") or "正在生成翻译结果。"
    else:
        cache_hits = int(progress.get("cache_hits", 0) or 0)
        llm_calls = int(progress.get("llm_calls", 0) or 0)
        extra = []
        if cache_hits:
            extra.append(f"缓存命中 {cache_hits} 段")
        if llm_calls:
            extra.append(f"模型请求 {llm_calls} 次")
        suffix = f"（{'，'.join(extra)}）" if extra else ""
        prefix = "已按选中内容分段翻译" if selection_text.strip() else "已按段落分批翻译"
        message = f"{prefix}，结果显示在独立窗口中，原文未改动。{suffix}"
    return f'<div class="doc-generated-summary">{html_module.escape(message)}</div>'


def _format_progress_message(progress: Dict[str, Any], in_progress: bool, phase: str = "translating") -> str:
    completed_batches = int(progress.get("completed_batches", 0) or 0)
    total_batches = int(progress.get("total_batches", 0) or 0)
    completed_segments = int(progress.get("completed_segments", 0) or 0)
    total_segments = int(progress.get("total_segments", 0) or 0)
    cache_hits = int(progress.get("cache_hits", 0) or 0)
    llm_calls = int(progress.get("llm_calls", 0) or 0)
    if phase == "dispatching":
        parts = [f"\u5df2\u62c6\u5206 {total_segments or completed_segments} \u6bb5"]
        if total_batches:
            parts.append(f"\u9884\u8ba1 {total_batches} \u6279")
        if cache_hits:
            parts.append(f"\u7f13\u5b58\u547d\u4e2d {cache_hits} \u6bb5")
        return " / ".join(parts) + "\u6b63\u5728\u5efa\u7acb\u7ffb\u8bd1\u8fde\u63a5\u3002"
    if in_progress:
        parts = [f"\u5df2\u5b8c\u6210 {completed_segments}/{total_segments or completed_segments} \u6bb5"]
        if total_batches:
            parts.append(f"{completed_batches}/{total_batches} \u6279")
        if cache_hits:
            parts.append(f"\u7f13\u5b58\u547d\u4e2d {cache_hits} \u6bb5")
        if llm_calls:
            parts.append(f"\u5df2\u53d1\u8d77 {llm_calls} \u6b21\u6a21\u578b\u8bf7\u6c42")
        return " / ".join(parts) + "\u3002"
    parts = [f"\u7ffb\u8bd1\u5b8c\u6210\uff0c\u5171 {completed_segments or total_segments} \u6bb5"]
    if cache_hits:
        parts.append(f"\u7f13\u5b58\u547d\u4e2d {cache_hits} \u6bb5")
    if llm_calls:
        parts.append(f"\u6a21\u578b\u8bf7\u6c42 {llm_calls} \u6b21")
    return " / ".join(parts) + "\u3002"


def _compute_progress_ratio(completed: int, total: int, phase: str = "translating") -> float:
    total_value = max(0, int(total or 0))
    if phase == "completed":
        return 1.0
    if phase == "finalizing":
        return 0.97
    if phase == "dispatching":
        return 0.12 if total_value > 0 else 0.08
    if total_value <= 0:
        return 0.18 if phase == "translating" else 0.0
    ratio = max(0.0, min(1.0, float(completed) / float(total_value)))
    if phase == "translating":
        return min(0.94, max(0.18, 0.18 + ratio * 0.76))
    return ratio
