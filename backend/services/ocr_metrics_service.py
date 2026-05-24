"""
OCR strategy metrics collection and aggregation.

Tracks how often the heavy OCR stage is triggered/used, how costly it is,
and whether difficult PDF cohorts are strong candidates for a dedicated
layout model in the future.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Iterable, List

from sqlalchemy.orm import Session

from database import Document, OcrStrategyMetric


_VISUAL_FILE_TYPES = {"png", "jpg", "jpeg", "bmp", "tiff", "tif", "webp"}
AUTO_PASS_CONFIDENCE_THRESHOLD = 0.90
LOW_CONFIDENCE_THRESHOLD = 0.75
MANUAL_BASELINE_MINUTES_PER_DOC = 4.0
ASSISTED_REVIEW_MINUTES_PER_DOC = 0.75
LOW_CONFIDENCE_REVIEW_MINUTES_PER_DOC = 1.5

_FILE_TYPE_GROUPS = {
    "doc": "word",
    "docx": "word",
    "xls": "excel",
    "xlsx": "excel",
    "pdf": "pdf",
    "txt": "text",
    "md": "text",
}

_FILE_TYPE_LABELS = {
    "word": "Word",
    "excel": "Excel",
    "pdf": "PDF",
    "text": "文本",
    "image": "图像",
    "unknown": "其他",
}


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _round(value: float, digits: int = 4) -> float:
    return round(float(value or 0.0), digits)


def _normalize_file_type_group(file_type: str) -> str:
    normalized = str(file_type or "").strip().lower()
    if normalized in _VISUAL_FILE_TYPES:
        return "image"
    return _FILE_TYPE_GROUPS.get(normalized, normalized or "unknown")


def _file_type_label(file_type_group: str) -> str:
    normalized = str(file_type_group or "").strip().lower()
    return _FILE_TYPE_LABELS.get(normalized, normalized.upper() if normalized else "其他")


def _iter_ocr_units(parsed: Dict[str, Any], file_type: str) -> List[Dict[str, Any]]:
    parsed = parsed or {}
    parsed_type = str(parsed.get("type", "") or file_type or "").lower()
    images = list(parsed.get("images", []) or [])

    units: List[Dict[str, Any]] = []
    for image in images:
        metadata = image.get("metadata", {}) or {}
        if metadata or image.get("ocr_items") or image.get("tables"):
            units.append(image)

    if parsed_type == "image" or str(file_type or "").lower() in _VISUAL_FILE_TYPES:
        metadata = parsed.get("metadata", {}) or {}
        if metadata or parsed.get("ocr_items") or parsed.get("tables"):
            units.append({
                "metadata": metadata,
                "ocr_items": parsed.get("ocr_items", []) or [],
                "tables": parsed.get("tables", []) or [],
            })

    return units


def build_ocr_strategy_metric(
    parsed: Dict[str, Any],
    file_type: str,
    document_id: int,
    document_name: str,
    extract_profile: str,
    parse_duration: float,
    total_extract_duration: float,
    llm_semantic_used: bool,
    llm_added_count: int,
    run_source: str = "live",
) -> Dict[str, Any]:
    parsed = parsed or {}
    metadata = parsed.get("metadata", {}) or {}
    units = _iter_ocr_units(parsed, file_type)
    normalized_file_type = str(file_type or "").lower()
    parsed_type = str(parsed.get("type", "") or "").lower()
    if not parsed_type:
        parsed_type = "image" if normalized_file_type in _VISUAL_FILE_TYPES else normalized_file_type

    confidences = []
    quality_scores = []
    structured_scores = []
    stage2_triggered = 0
    stage2_used = 0
    preferred_structures = 0
    rendered_clip_count = 0
    rendered_clip_preferred_count = 0

    for unit in units:
        unit_meta = unit.get("metadata", {}) or {}
        confidences.append(_safe_float(unit_meta.get("ocr_confidence", 0.0)))
        quality_scores.append(_safe_float(unit_meta.get("ocr_quality_score", 0.0)))
        structured_scores.append(_safe_float(unit_meta.get("structured_table_score", 0.0)))

        if bool(unit_meta.get("ocr_stage2_triggered")):
            stage2_triggered += 1
        if bool(unit_meta.get("ocr_stage2_used")):
            stage2_used += 1
        if bool(unit_meta.get("has_preferred_structure")):
            preferred_structures += 1

        strategy = str(unit_meta.get("pdf_image_strategy", "") or "")
        if strategy in {"rendered_clip_only", "rendered_clip_preferred"}:
            rendered_clip_count += 1
        if strategy == "rendered_clip_preferred":
            rendered_clip_preferred_count += 1

    embedded_image_count = _safe_int(metadata.get("embedded_image_count", len(parsed.get("images", []) or [])))
    full_page_ocr_used = bool(metadata.get("full_page_ocr_used"))
    native_text_chars = _safe_int(metadata.get("native_text_char_count", 0))
    pdf_scan_like = bool(
        parsed_type == "pdf" and (
            full_page_ocr_used
            or (embedded_image_count > 0 and native_text_chars < 240)
        )
    )

    return {
        "document_id": int(document_id),
        "document_name": str(document_name or ""),
        "file_type": normalized_file_type,
        "parsed_type": parsed_type,
        "extract_profile": str(extract_profile or "balanced"),
        "run_source": str(run_source or "live"),
        "text_length": len(str(parsed.get("full_text") or parsed.get("text_content") or "")),
        "native_text_char_count": native_text_chars,
        "embedded_image_count": embedded_image_count if parsed_type != "image" else max(embedded_image_count, 1),
        "ocr_image_count": len(units),
        "preferred_structure_count": preferred_structures,
        "stage2_triggered_count": stage2_triggered,
        "stage2_used_count": stage2_used,
        "rendered_clip_count": rendered_clip_count,
        "rendered_clip_preferred_count": rendered_clip_preferred_count,
        "parse_duration": _round(parse_duration, 3),
        "total_extract_duration": _round(total_extract_duration, 3),
        "avg_ocr_confidence": _round(sum(confidences) / len(confidences), 4) if confidences else 0.0,
        "avg_ocr_quality_score": _round(sum(quality_scores) / len(quality_scores), 4) if quality_scores else 0.0,
        "avg_structured_table_score": _round(sum(structured_scores) / len(structured_scores), 4) if structured_scores else 0.0,
        "full_page_ocr_used": full_page_ocr_used,
        "pdf_scan_like": pdf_scan_like,
        "llm_semantic_used": bool(llm_semantic_used),
        "llm_added_count": max(_safe_int(llm_added_count), 0),
    }


def record_ocr_strategy_metric(
    db: Session,
    document: Document,
    parsed: Dict[str, Any],
    extract_profile: str,
    parse_duration: float,
    total_extract_duration: float,
    llm_semantic_used: bool,
    llm_added_count: int,
    run_source: str = "live",
) -> OcrStrategyMetric:
    payload = build_ocr_strategy_metric(
        parsed=parsed,
        file_type=document.file_type,
        document_id=document.id,
        document_name=document.filename,
        extract_profile=extract_profile,
        parse_duration=parse_duration,
        total_extract_duration=total_extract_duration,
        llm_semantic_used=llm_semantic_used,
        llm_added_count=llm_added_count,
        run_source=run_source,
    )
    metric = OcrStrategyMetric(**payload)
    db.add(metric)
    return metric


def _aggregate_rows(rows: Iterable[OcrStrategyMetric]) -> Dict[str, Any]:
    rows = list(rows)
    doc_count = len(rows)
    image_count = sum(int(row.ocr_image_count or 0) for row in rows)
    stage2_triggered = sum(int(row.stage2_triggered_count or 0) for row in rows)
    stage2_used = sum(int(row.stage2_used_count or 0) for row in rows)
    preferred_structures = sum(int(row.preferred_structure_count or 0) for row in rows)
    rendered_clips = sum(int(row.rendered_clip_count or 0) for row in rows)
    rendered_clip_preferred = sum(int(row.rendered_clip_preferred_count or 0) for row in rows)

    total_parse_duration = sum(_safe_float(row.parse_duration) for row in rows)
    total_extract_duration = sum(_safe_float(row.total_extract_duration) for row in rows)
    total_llm_added = sum(int(row.llm_added_count or 0) for row in rows)
    llm_doc_count = sum(1 for row in rows if bool(row.llm_semantic_used))
    scan_like_count = sum(1 for row in rows if bool(row.pdf_scan_like))
    full_page_ocr_count = sum(1 for row in rows if bool(row.full_page_ocr_used))

    return {
        "documents": doc_count,
        "ocr_images": image_count,
        "stage2_triggered_images": stage2_triggered,
        "stage2_used_images": stage2_used,
        "stage2_trigger_rate": _round(stage2_triggered / image_count, 4) if image_count else 0.0,
        "stage2_use_rate": _round(stage2_used / image_count, 4) if image_count else 0.0,
        "preferred_structure_rate": _round(preferred_structures / image_count, 4) if image_count else 0.0,
        "rendered_clip_rate": _round(rendered_clips / image_count, 4) if image_count else 0.0,
        "rendered_clip_preferred_rate": _round(rendered_clip_preferred / image_count, 4) if image_count else 0.0,
        "avg_parse_duration": _round(total_parse_duration / doc_count, 3) if doc_count else 0.0,
        "avg_total_extract_duration": _round(total_extract_duration / doc_count, 3) if doc_count else 0.0,
        "avg_images_per_doc": _round(image_count / doc_count, 3) if doc_count else 0.0,
        "avg_llm_added_count": _round(total_llm_added / doc_count, 3) if doc_count else 0.0,
        "llm_semantic_use_rate": _round(llm_doc_count / doc_count, 4) if doc_count else 0.0,
        "scan_like_rate": _round(scan_like_count / doc_count, 4) if doc_count else 0.0,
        "full_page_ocr_rate": _round(full_page_ocr_count / doc_count, 4) if doc_count else 0.0,
    }


def _quality_band(row: OcrStrategyMetric) -> str:
    confidence = _safe_float(getattr(row, "avg_ocr_confidence", 0.0))
    if confidence >= AUTO_PASS_CONFIDENCE_THRESHOLD:
        return "auto_pass"
    if confidence < LOW_CONFIDENCE_THRESHOLD:
        return "low_confidence"
    return "assisted_review"


def _aggregate_business_rows(rows: Iterable[OcrStrategyMetric]) -> Dict[str, Any]:
    rows = list(rows)
    documents = len(rows)
    auto_pass_documents = 0
    assisted_review_documents = 0
    low_confidence_review_documents = 0
    total_confidence = 0.0
    total_duration = 0.0

    for row in rows:
        quality_band = _quality_band(row)
        if quality_band == "auto_pass":
            auto_pass_documents += 1
        elif quality_band == "low_confidence":
            low_confidence_review_documents += 1
        else:
            assisted_review_documents += 1
        total_confidence += _safe_float(getattr(row, "avg_ocr_confidence", 0.0))
        total_duration += _safe_float(getattr(row, "total_extract_duration", 0.0))

    estimated_validation_minutes = (
        assisted_review_documents * ASSISTED_REVIEW_MINUTES_PER_DOC
        + low_confidence_review_documents * LOW_CONFIDENCE_REVIEW_MINUTES_PER_DOC
    )
    manual_baseline_minutes = documents * MANUAL_BASELINE_MINUTES_PER_DOC
    estimated_time_saved_minutes = max(0.0, manual_baseline_minutes - estimated_validation_minutes)

    return {
        "documents": documents,
        "auto_pass_documents": auto_pass_documents,
        "assisted_review_documents": assisted_review_documents,
        "low_confidence_review_documents": low_confidence_review_documents,
        "auto_pass_rate": _round(auto_pass_documents / documents, 4) if documents else 0.0,
        "assisted_review_rate": _round(assisted_review_documents / documents, 4) if documents else 0.0,
        "low_confidence_review_rate": _round(low_confidence_review_documents / documents, 4) if documents else 0.0,
        "avg_ocr_confidence": _round(total_confidence / documents, 4) if documents else 0.0,
        "avg_total_extract_duration": _round(total_duration / documents, 3) if documents else 0.0,
        "manual_baseline_minutes": _round(manual_baseline_minutes, 2),
        "estimated_validation_minutes": _round(estimated_validation_minutes, 2),
        "estimated_time_saved_minutes": _round(estimated_time_saved_minutes, 2),
    }


def _recent_slowest(rows: Iterable[OcrStrategyMetric], limit: int = 5) -> List[Dict[str, Any]]:
    ranked = sorted(rows, key=lambda row: _safe_float(row.total_extract_duration), reverse=True)[:limit]
    return [
        {
            "document_id": row.document_id,
            "document_name": row.document_name,
            "file_type": row.file_type,
            "parsed_type": row.parsed_type,
            "extract_profile": row.extract_profile,
            "ocr_images": int(row.ocr_image_count or 0),
            "stage2_triggered_images": int(row.stage2_triggered_count or 0),
            "stage2_used_images": int(row.stage2_used_count or 0),
            "parse_duration": _round(row.parse_duration, 3),
            "total_extract_duration": _round(row.total_extract_duration, 3),
            "full_page_ocr_used": bool(row.full_page_ocr_used),
            "pdf_scan_like": bool(row.pdf_scan_like),
            "llm_semantic_used": bool(row.llm_semantic_used),
            "llm_added_count": int(row.llm_added_count or 0),
        }
        for row in ranked
    ]


def _build_daily_trend(rows: Iterable[OcrStrategyMetric], days: int) -> List[Dict[str, Any]]:
    rows = list(rows)
    today = dt.datetime.utcnow().date()
    start_date = today - dt.timedelta(days=max(days - 1, 0))
    grouped: Dict[dt.date, List[OcrStrategyMetric]] = {}
    for row in rows:
        created_at = getattr(row, "created_at", None)
        day = created_at.date() if created_at else today
        grouped.setdefault(day, []).append(row)

    points: List[Dict[str, Any]] = []
    for offset in range(days):
        current_day = start_date + dt.timedelta(days=offset)
        subset = grouped.get(current_day, [])
        business = _aggregate_business_rows(subset)
        points.append(
            {
                "date": current_day.isoformat(),
                "label": current_day.strftime("%m-%d"),
                "documents": business["documents"],
                "auto_pass_rate": business["auto_pass_rate"],
                "low_confidence_review_rate": business["low_confidence_review_rate"],
                "avg_total_extract_duration": business["avg_total_extract_duration"],
            }
        )
    return points


def _build_file_type_effectiveness(rows: Iterable[OcrStrategyMetric]) -> List[Dict[str, Any]]:
    rows = list(rows)
    grouped: Dict[str, List[OcrStrategyMetric]] = {}
    for row in rows:
        group = _normalize_file_type_group(getattr(row, "file_type", ""))
        grouped.setdefault(group, []).append(row)

    results: List[Dict[str, Any]] = []
    total_documents = max(len(rows), 1)
    for file_type_group, subset in grouped.items():
        business = _aggregate_business_rows(subset)
        results.append(
            {
                "file_type": file_type_group,
                "label": _file_type_label(file_type_group),
                "documents": business["documents"],
                "share_of_volume": _round(business["documents"] / total_documents, 4),
                "auto_pass_rate": business["auto_pass_rate"],
                "low_confidence_review_rate": business["low_confidence_review_rate"],
                "avg_total_extract_duration": business["avg_total_extract_duration"],
                "avg_ocr_confidence": business["avg_ocr_confidence"],
            }
        )
    return sorted(results, key=lambda item: (-int(item.get("documents", 0)), str(item.get("label", ""))))


def build_layout_model_recommendation(summary: Dict[str, Any]) -> Dict[str, Any]:
    cohorts = summary.get("cohorts", {}) or {}
    candidate_names = ["pdf_scan_like", "pdf_embedded_images"]
    targets: List[Dict[str, Any]] = []

    for name in candidate_names:
        cohort = cohorts.get(name) or {}
        documents = int(cohort.get("documents") or 0)
        if documents < 2:
            continue

        reasons: List[str] = []
        if float(cohort.get("stage2_trigger_rate", 0.0)) >= 0.35:
            reasons.append("二阶段 OCR 触发率偏高")
        if float(cohort.get("stage2_use_rate", 0.0)) >= 0.18:
            reasons.append("二阶段 OCR 实际接管率偏高")
        if float(cohort.get("avg_parse_duration", 0.0)) >= 6.0:
            reasons.append("平均解析耗时偏高")
        if float(cohort.get("avg_total_extract_duration", 0.0)) >= 15.0:
            reasons.append("平均总抽取耗时偏高")
        if float(cohort.get("preferred_structure_rate", 1.0)) < 0.72:
            reasons.append("结构化恢复命中率偏低")
        if name == "pdf_scan_like" and float(cohort.get("full_page_ocr_rate", 0.0)) >= 0.5:
            reasons.append("扫描式 PDF 比例偏高")

        if len(reasons) >= 2:
            targets.append({
                "cohort": name,
                "documents": documents,
                "reasons": reasons,
            })

    should_evaluate = bool(targets)
    return {
        "should_evaluate_layout_model": should_evaluate,
        "targets": targets,
        "note": "该结论基于近期 OCR 策略指标推断，适合作为是否引入 PDF/扫描件专用版面模型的决策参考。",
    }


def get_ocr_strategy_summary(db: Session, days: int = 30, limit: int = 500) -> Dict[str, Any]:
    days = max(1, min(int(days or 30), 365))
    limit = max(1, min(int(limit or 500), 5000))
    cutoff = dt.datetime.utcnow() - dt.timedelta(days=days)

    rows = (
        db.query(OcrStrategyMetric)
        .filter(OcrStrategyMetric.created_at >= cutoff)
        .order_by(OcrStrategyMetric.created_at.desc(), OcrStrategyMetric.id.desc())
        .limit(limit)
        .all()
    )

    overall = _aggregate_rows(rows)
    by_file_type: Dict[str, Dict[str, Any]] = {}
    for file_type in sorted({str(row.file_type or "") for row in rows}):
        subset = [row for row in rows if str(row.file_type or "") == file_type]
        by_file_type[file_type or "unknown"] = _aggregate_rows(subset)

    by_run_source: Dict[str, Dict[str, Any]] = {}
    for run_source in sorted({str(row.run_source or "live") for row in rows}):
        subset = [row for row in rows if str(row.run_source or "live") == run_source]
        by_run_source[run_source or "live"] = _aggregate_rows(subset)

    cohorts = {
        "pdf_scan_like": _aggregate_rows([row for row in rows if row.parsed_type == "pdf" and bool(row.pdf_scan_like)]),
        "pdf_embedded_images": _aggregate_rows(
            [row for row in rows if row.parsed_type == "pdf" and int(row.embedded_image_count or 0) > 0]
        ),
        "visual_uploads": _aggregate_rows([row for row in rows if str(row.file_type or "").lower() in _VISUAL_FILE_TYPES]),
        "docx_mixed_images": _aggregate_rows(
            [row for row in rows if row.parsed_type in {"docx", "doc"} and int(row.embedded_image_count or 0) > 0]
        ),
    }

    summary = {
        "window_days": days,
        "sample_limit": limit,
        "overall": overall,
        "by_file_type": by_file_type,
        "by_run_source": by_run_source,
        "cohorts": cohorts,
        "slowest_documents": _recent_slowest(rows),
        "business_summary": {
            "overall": _aggregate_business_rows(rows),
            "daily_trend": _build_daily_trend(rows, days),
            "file_type_effectiveness": _build_file_type_effectiveness(rows),
            "formula": {
                "auto_pass_confidence_threshold": AUTO_PASS_CONFIDENCE_THRESHOLD,
                "low_confidence_threshold": LOW_CONFIDENCE_THRESHOLD,
                "manual_baseline_minutes_per_doc": MANUAL_BASELINE_MINUTES_PER_DOC,
                "assisted_review_minutes_per_doc": ASSISTED_REVIEW_MINUTES_PER_DOC,
                "low_confidence_review_minutes_per_doc": LOW_CONFIDENCE_REVIEW_MINUTES_PER_DOC,
                "estimated_time_saved_formula": (
                    "预计节省时间 = 处理文档数 × 人工基线时长 - 验证时间；"
                    "其中验证时间 = 中等置信文档数 × 0.75 分钟 + 低置信文档数 × 1.5 分钟"
                ),
            },
        },
        "notes": [],
    }
    if "backfill_parse" in by_run_source:
        summary["notes"].append("backfill_parse 样本来自历史文档回填，total_extract_duration 以 parse_duration 近似表示。")
    summary["layout_model_recommendation"] = build_layout_model_recommendation(summary)
    return summary
