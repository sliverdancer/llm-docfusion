from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import UPLOAD_DIR
from parsers import get_parser
from services.fill_target_service import build_template_fill_target_model


DATE_RANGE_PATTERNS = (
    re.compile(r"(?:从|自)\s*(\d{4}[/-]\d{1,2}[/-]\d{1,2})\s*(?:到|至|-|~|～)\s*(\d{4}[/-]\d{1,2}[/-]\d{1,2})"),
    re.compile(r"(\d{4}[/-]\d{1,2}[/-]\d{1,2})\s*(?:到|至|-|~|～)\s*(\d{4}[/-]\d{1,2}[/-]\d{1,2})"),
)

ENTITY_LEVEL_HINTS = {
    "country": ("国家/地区", "国家地区", "国家", "country", "country/region", "region"),
    "province": ("省份", "省级", "省", "州", "province", "province/state", "state", "province_state"),
    "city": ("城市", "city"),
    "site": ("站点", "监测点", "监测站", "site", "station"),
    "product": ("商品", "产品", "sku", "product"),
    "person": ("人员", "用户", "person", "user"),
}

TIME_HINTS = {
    "daily": ("每日", "按日", "每天", "日度", "daily", "per day"),
    "monthly": ("按月", "月度", "monthly"),
    "yearly": ("年度", "按年", "yearly", "annual"),
    "snapshot": ("最新", "快照", "snapshot", "latest"),
}

SOURCE_PRIORITY_HINTS = {
    "structured": ("结构化", "excel", "xlsx", "表格"),
    "narrative": ("说明文档", "补充文档", "文本", "叙述", "docx", "pdf", "txt", "md"),
}

DATE_HEADER_HINTS = ("日期", "时间", "date", "time", "day", "report_date", "update_date")
COUNTRY_HINTS = ("国家", "国家/地区", "国家地区", "country", "country/region", "region")
PROVINCE_HINTS = ("省", "省份", "州", "province", "state", "province_state")
CITY_HINTS = ("城市", "city")
SITE_HINTS = ("站点", "监测点", "监测站", "site", "station")
PRODUCT_HINTS = ("商品", "产品", "sku", "product")
PERSON_HINTS = ("人员", "用户", "person", "user")

ALL_MATCHING_HINTS = (
    "全部填上",
    "都填进去",
    "全部匹配记录",
    "保留全部明细",
    "尽量保留全部明细",
    "全部符合条件",
    "所有符合条件",
    "全部符合要求",
    "所有符合要求",
)
LATEST_SNAPSHOT_HINTS = ("最新一条", "保留最新", "最新数据", "最新结果", "快照")
DETAIL_FIRST_HINTS = ("明细优先", "保留更多明细", "更多历史记录", "展开明细", "detail first", "detail")
EXPAND_DISALLOW_HINTS = ("不要扩展模板", "不要新增列", "不要改模板", "保持模板不变")


def _normalize_text(text: Any) -> str:
    return str(text or "").strip()


def _normalize_key(text: Any) -> str:
    return re.sub(r"[\s_:/\\\-()（）【】\[\],，。；;]+", "", _normalize_text(text)).lower()


def _safe_iso_date(text: str) -> Optional[str]:
    raw = _normalize_text(text).replace(".", "/").replace("-", "/")
    if not raw:
        return None
    for fmt in ("%Y/%m/%d", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _safe_iso_datetime(text: str) -> Optional[str]:
    raw = _normalize_text(text).replace("/", "-")
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return None


def _extract_text_from_uploaded_constraint(filename: str, content: bytes) -> str:
    suffix = Path(filename or "").suffix or ".txt"
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=str(UPLOAD_DIR)) as temp_file:
            temp_file.write(content)
            temp_path = temp_file.name
        parser = get_parser(temp_path)
        try:
            parsed = parser.parse(temp_path, profile="balanced")
        except TypeError:
            parsed = parser.parse(temp_path)
        parsed = parsed or {}
        return _normalize_text(parsed.get("full_text") or parsed.get("text_content") or parsed.get("content"))
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def parse_constraint_payload(constraint_text: Optional[str], constraint_file: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    raw_text_parts: List[str] = []
    direct_text = _normalize_text(constraint_text)
    if direct_text:
        raw_text_parts.append(direct_text)

    file_text = ""
    if constraint_file and constraint_file.get("content"):
        file_text = _extract_text_from_uploaded_constraint(
            str(constraint_file.get("filename", "") or "constraint.txt"),
            constraint_file.get("content", b""),
        )
        if file_text:
            raw_text_parts.append(file_text)

    raw_text = "\n".join(part for part in raw_text_parts if part).strip()
    return {
        "raw_text": raw_text,
        "direct_text": direct_text,
        "file_text": file_text,
        "filename": str(constraint_file.get("filename", "") or "") if constraint_file else "",
        "active": bool(raw_text),
    }


def _extract_date_range(raw_text: str) -> Optional[Dict[str, str]]:
    text = _normalize_text(raw_text)
    explicit_datetimes = [
        _safe_iso_datetime(match)
        for match in re.findall(r"\d{4}[/-]\d{1,2}[/-]\d{1,2}\s+\d{1,2}:\d{2}:\d{2}(?:\.\d+)?", text)
    ]
    explicit_datetimes = [item for item in explicit_datetimes if item]
    if explicit_datetimes:
        unique = list(dict.fromkeys(explicit_datetimes))
        if len(unique) == 1:
            return {"start": unique[0], "end": unique[0]}

    for pattern in DATE_RANGE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        start = _safe_iso_date(match.group(1))
        end = _safe_iso_date(match.group(2))
        if start and end:
            return {"start": start, "end": end}
    return None


def _extract_entity_scope(raw_text: str) -> Dict[str, Any]:
    text = _normalize_text(raw_text)
    normalized = _normalize_key(text)
    level = ""

    for candidate, hints in ENTITY_LEVEL_HINTS.items():
        if any(_normalize_key(hint) in normalized for hint in hints):
            level = candidate
            break

    include: List[str] = []
    exclude: List[str] = []
    labeled_patterns = [
        ("country", re.compile(r"(?:国家/地区|国家地区|国家)\s*[:：]\s*([^\s,，。；;]+)")),
        ("province", re.compile(r"(?:省份|省级|省|州)\s*[:：]\s*([^\s,，。；;]+)")),
        ("city", re.compile(r"(?:城市)\s*[:：]\s*([^\s,，。；;]+)")),
        ("site", re.compile(r"(?:站点|监测点|监测站)\s*[:：]\s*([^\s,，。；;]+)")),
    ]
    for candidate_level, pattern in labeled_patterns:
        matches = [str(item or "").strip() for item in pattern.findall(text) if str(item or "").strip()]
        if matches:
            if not level:
                level = candidate_level
            for item in matches:
                if item not in include:
                    include.append(item)

    if "中国" in text or "china" in text.lower():
        include.append("中国")

    if any(token in text for token in ("不要按省份", "不按省份", "不要按省")):
        level = "country"
    if any(token in text for token in ("不要按国家", "不按国家", "不要按国家/地区")):
        level = "province"

    return {"level": level, "include": include, "exclude": exclude}


def _extract_preferred_granularity(raw_text: str) -> Dict[str, str]:
    text = _normalize_text(raw_text)
    normalized = _normalize_key(text)
    entity = ""
    for candidate, hints in ENTITY_LEVEL_HINTS.items():
        if any(_normalize_key(hint) in normalized for hint in hints):
            entity = candidate
            break

    time_grain = ""
    for candidate, hints in TIME_HINTS.items():
        if any(_normalize_key(hint) in normalized for hint in hints):
            time_grain = candidate
            break

    if any(token in text for token in ALL_MATCHING_HINTS) and not time_grain:
        time_grain = "daily"

    return {"entity": entity, "time": time_grain}


def _extract_merge_policy(raw_text: str) -> str:
    text = _normalize_text(raw_text)
    normalized = _normalize_key(text)
    if any(token in text for token in ALL_MATCHING_HINTS):
        return "combine_all_matching"
    if any(token in text for token in LATEST_SNAPSHOT_HINTS):
        return "latest_snapshot"
    if any(token in text for token in DETAIL_FIRST_HINTS) or "detailfirst" in normalized:
        return "detail_first"
    return "auto"


def _extract_source_priority(raw_text: str) -> List[str]:
    text = _normalize_text(raw_text)
    normalized = _normalize_key(text)
    priorities: List[str] = []

    for key, hints in SOURCE_PRIORITY_HINTS.items():
        if any(_normalize_key(hint) in normalized for hint in hints):
            priorities.append(key)

    ordered: List[str] = []
    for key in priorities:
        if key not in ordered:
            ordered.append(key)
    return ordered


def _extract_must_include_fields(raw_text: str, template_fields: List[str]) -> List[str]:
    if not raw_text or not template_fields:
        return []
    normalized_text = _normalize_key(raw_text)
    selected: List[str] = []
    for field in template_fields:
        key = _normalize_key(field)
        if key and key in normalized_text:
            selected.append(field)
    return selected[:12]


def _detect_entity_grain(headers: List[str], text_hint: str = "") -> Tuple[str, float]:
    normalized_headers = [_normalize_key(header) for header in headers if _normalize_text(header)]
    normalized_joined = _normalize_key(" ".join(headers) + " " + _normalize_text(text_hint))

    checks = [
        ("country", COUNTRY_HINTS),
        ("province", PROVINCE_HINTS),
        ("city", CITY_HINTS),
        ("site", SITE_HINTS),
        ("product", PRODUCT_HINTS),
        ("person", PERSON_HINTS),
    ]
    for grain, hints in checks:
        if any(any(_normalize_key(hint) in header for hint in hints) for header in normalized_headers):
            return grain, 0.92
        if any(_normalize_key(hint) in normalized_joined for hint in hints):
            return grain, 0.68
    return "", 0.0


def _detect_time_grain(headers: List[str], rows: List[List[Any]]) -> Tuple[str, float]:
    normalized_headers = [_normalize_key(header) for header in headers if _normalize_text(header)]
    has_date = any(any(_normalize_key(hint) in header for hint in DATE_HEADER_HINTS) for header in normalized_headers)
    if not has_date:
        return "none", 0.8
    return ("daily", 0.85) if len(rows or []) > 1 else ("snapshot", 0.7)


def _summarize_template(template_structure: Dict[str, Any]) -> Dict[str, Any]:
    target_model = build_template_fill_target_model(template_structure)
    core_fields = list(target_model.get("core_fields", []) or [])
    optional_fields = list(target_model.get("optional_fields", []) or [])
    sheets = template_structure.get("sheets", []) or template_structure.get("tables", []) or []
    headers = [
        str(header.get("name", "") or "").strip()
        for sheet in sheets
        for header in (sheet.get("headers", []) or [])
        if isinstance(header, dict) and str(header.get("name", "") or "").strip()
    ]
    entity_grain, entity_confidence = _detect_entity_grain(headers)
    time_grain, time_confidence = _detect_time_grain(headers, [])
    return {
        "core_fields": core_fields,
        "optional_fields": optional_fields,
        "headers": headers,
        "entity_grain": entity_grain,
        "entity_grain_confidence": entity_confidence,
        "time_grain": time_grain,
        "time_grain_confidence": time_confidence,
        "supports_date_dimension": time_grain != "none",
        "orientation": target_model.get("orientation", ""),
        "target_model": target_model,
    }


def _summarize_source_contexts(source_contexts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    summaries: List[Dict[str, Any]] = []
    for context in source_contexts or []:
        tables = list(context.get("tables", []) or [])
        headers: List[str] = []
        rows: List[List[Any]] = []
        if tables:
            headers = list(tables[0].get("headers", []) or [])
            rows = list(tables[0].get("rows", []) or [])
        entity_grain, entity_confidence = _detect_entity_grain(headers, str(context.get("text_preview", "") or ""))
        time_grain, time_confidence = _detect_time_grain(headers, rows)
        summaries.append(
            {
                "filename": str(context.get("filename", "") or ""),
                "file_type": str(context.get("file_type", "") or "").lower(),
                "entity_grain": entity_grain,
                "entity_grain_confidence": entity_confidence,
                "time_grain": time_grain,
                "time_grain_confidence": time_confidence,
                "supports_date_dimension": time_grain != "none",
                "headers": headers[:24],
                "row_count": int(tables[0].get("row_count", len(rows)) if tables else 0),
                "has_tables": bool(tables),
            }
        )
    return summaries


def _derive_required_dimensions(date_range: Optional[Dict[str, str]], entity_scope: Dict[str, Any], source_summaries: List[Dict[str, Any]]) -> List[str]:
    required: List[str] = []
    if date_range and date_range.get("start") and date_range.get("end"):
        required.append("date")
    if entity_scope.get("level") or entity_scope.get("include") or entity_scope.get("exclude"):
        required.append("entity")
        if str(entity_scope.get("level", "") or "").strip() == "site":
            required.append("site")

    if not required and any(item.get("time_grain") in {"daily", "monthly", "yearly"} for item in source_summaries):
        required.append("date")

    ordered: List[str] = []
    for item in required:
        if item and item not in ordered:
            ordered.append(item)
    return ordered


def _derive_preserve_matches(parsed: Dict[str, Any]) -> str:
    merge_policy = str(parsed.get("merge_policy", "") or "").strip().lower()
    row_filter = dict(parsed.get("row_filter") or {})
    has_filters = bool(row_filter.get("date_range")) or bool((row_filter.get("entity_scope") or {}).get("level")) or bool((row_filter.get("entity_scope") or {}).get("include")) or bool((row_filter.get("entity_scope") or {}).get("exclude"))

    if merge_policy == "combine_all_matching":
        return "all_matching"
    if merge_policy == "latest_snapshot":
        return "latest_snapshot"
    if merge_policy == "detail_first":
        return "all_matching"
    if has_filters:
        return "all_matching"
    return "auto"


def _derive_row_filter(parsed: Dict[str, Any]) -> Dict[str, Any]:
    row_filter = {}
    if parsed.get("date_range"):
        row_filter["date_range"] = dict(parsed.get("date_range") or {})
    entity_scope = dict(parsed.get("entity_scope") or {})
    if entity_scope.get("level") or entity_scope.get("include") or entity_scope.get("exclude"):
        row_filter["entity_scope"] = entity_scope
    return row_filter


def _derive_merge_policy_from_preserve(preserve_matches: str, current_merge_policy: str) -> str:
    merge_policy = str(current_merge_policy or "").strip().lower()
    if merge_policy in {"combine_all_matching", "latest_snapshot", "detail_first"}:
        return merge_policy
    if preserve_matches == "all_matching":
        return "combine_all_matching"
    if preserve_matches == "latest_snapshot":
        return "latest_snapshot"
    return "auto"


def _can_safely_expand_template(template_summary: Dict[str, Any], required_dimensions: List[str], raw_text: str) -> bool:
    if not required_dimensions:
        return True
    if any(token in raw_text for token in EXPAND_DISALLOW_HINTS):
        return False
    # 目前仅在模板已经表达这些维度时视为安全；保留这里作为后续扩展入口。
    supported = set()
    if template_summary.get("supports_date_dimension"):
        supported.add("date")
    if template_summary.get("entity_grain"):
        supported.add("entity")
        if str(template_summary.get("entity_grain", "") or "") == "site":
            supported.add("site")
    return set(required_dimensions).issubset(supported)


def _merge_constraint_dicts(base: Dict[str, Any], llm_data: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for key in (
        "date_range",
        "entity_scope",
        "preferred_granularity",
        "merge_policy",
        "source_priority",
        "must_include_fields",
        "notes",
        "confidence",
        "row_filter",
        "preserve_matches",
        "required_dimensions",
        "source_preference",
    ):
        base_value = merged.get(key)
        if base_value not in (None, "", [], {}):
            if key in {"merge_policy", "preserve_matches"} and str(base_value).strip().lower() == "auto":
                pass
            else:
                continue
        candidate = llm_data.get(key)
        if candidate not in (None, "", [], {}):
            merged[key] = candidate
    return merged


def _render_constraint_summary(parsed: Dict[str, Any]) -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    date_range = parsed.get("date_range") or {}
    if date_range.get("start") and date_range.get("end"):
        rows.append({"label": "时间范围", "value": f"{date_range['start']} - {date_range['end']}"})

    entity_scope = parsed.get("entity_scope") or {}
    level = str(entity_scope.get("level", "") or "").strip()
    if level:
        label_map = {
            "country": "国家/地区",
            "province": "省级",
            "city": "城市",
            "site": "站点",
            "product": "商品",
            "person": "人员",
        }
        rows.append({"label": "对象范围", "value": label_map.get(level, level)})
    if entity_scope.get("include"):
        rows.append({"label": "优先对象", "value": "、".join(entity_scope.get("include", [])[:6])})

    preserve_matches = str(parsed.get("preserve_matches", "") or "").strip()
    preserve_map = {
        "all_matching": "尽量保留所有符合条件的记录",
        "latest_snapshot": "优先保留最新结果",
        "auto": "交给系统自动判断",
    }
    if preserve_matches:
        rows.append({"label": "匹配保留策略", "value": preserve_map.get(preserve_matches, preserve_matches)})

    source_preference = parsed.get("source_preference") or parsed.get("source_priority") or []
    if source_preference:
        priority_map = {"structured": "结构化数据优先", "narrative": "说明文档补缺"}
        rows.append({"label": "来源优先级", "value": " -> ".join(priority_map.get(item, item) for item in source_preference)})

    required_dimensions = list(parsed.get("required_dimensions", []) or [])
    if required_dimensions:
        dimension_map = {"date": "日期", "entity": "对象", "site": "站点"}
        rows.append({"label": "关键维度", "value": "、".join(dimension_map.get(item, item) for item in required_dimensions)})

    notes = str(parsed.get("notes", "") or "").strip()
    if notes:
        rows.append({"label": "系统理解说明", "value": notes})
    return rows


def _build_conflict_payload(parsed: Dict[str, Any], template_summary: Dict[str, Any], source_summaries: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    preserve_matches = str(parsed.get("preserve_matches", "") or "").strip().lower()
    required_dimensions = list(parsed.get("required_dimensions", []) or [])
    if preserve_matches != "all_matching" or not required_dimensions:
        return None

    template_supported = set()
    if template_summary.get("supports_date_dimension"):
        template_supported.add("date")
    if template_summary.get("entity_grain"):
        template_supported.add("entity")
        if str(template_summary.get("entity_grain", "") or "") == "site":
            template_supported.add("site")

    missing_dimensions = [item for item in required_dimensions if item not in template_supported]
    has_repeated_time_sources = any(item.get("time_grain") in {"daily", "monthly", "yearly"} for item in source_summaries)
    if "date" not in missing_dimensions or not has_repeated_time_sources:
        return None

    if _can_safely_expand_template(template_summary, required_dimensions, str(parsed.get("raw_text", "") or "")):
        return None

    return {
        "code": "template_missing_date_dimension",
        "headline": "这份模板暂时承载不了全部时间明细",
        "reason": "你这次要求先筛选日期再尽量保留全部匹配记录，但模板里没有日期列。继续强行填写会丢掉时间区分，系统不会静默降级。",
        "recommended_option_id": "latest_snapshot",
        "options": [
            {
                "id": "latest_snapshot",
                "label": "改为只保留每个对象的最新结果（推荐）",
                "description": "继续沿用当前模板结构，避免把不同日期的数据混在一起。",
                "fill_strategy": "latest_snapshot",
                "header_match_mode": "expanded",
                "merge_policy": "latest_snapshot",
            },
            {
                "id": "constraint_cancel",
                "label": "先取消本次填写",
                "description": "先调整模板或约束，再重新开始。",
                "fill_strategy": "auto",
                "header_match_mode": "expanded",
                "action": "cancel",
            },
            {
                "id": "fill_all",
                "label": "全部填入（忽略日期区分）",
                "description": "将所有符合日期范围的数据全部填入模板，不按日期去重。模板会自动扩展行。",
                "fill_strategy": "detail_first",
                "header_match_mode": "expanded",
                "merge_policy": "combine_all_matching",
            },
            {
                "id": "auto",
                "label": "交给系统自动判断",
                "description": "系统会优先选择更稳妥、且不破坏模板语义的方式。",
                "fill_strategy": "auto",
                "header_match_mode": "expanded",
                "merge_policy": "latest_snapshot",
            },
        ],
    }


class ConstraintService:
    def analyze_constraints(
        self,
        template_filename: str,
        template_structure: Dict[str, Any],
        source_contexts: List[Dict[str, Any]],
        constraint_text: Optional[str] = None,
        constraint_file: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload = parse_constraint_payload(constraint_text, constraint_file)
        template_summary = _summarize_template(template_structure)
        source_summaries = _summarize_source_contexts(source_contexts)

        if not payload.get("active"):
            return {
                "active": False,
                "raw_text": "",
                "parsed": {},
                "summary_rows": [],
                "template_summary": template_summary,
                "source_summaries": source_summaries,
                "conflict": None,
            }

        raw_text = payload.get("raw_text", "")
        date_range = _extract_date_range(raw_text)
        entity_scope = _extract_entity_scope(raw_text)
        preferred_granularity = _extract_preferred_granularity(raw_text)
        merge_policy = _extract_merge_policy(raw_text)
        source_priority = _extract_source_priority(raw_text) or ["structured", "narrative"]
        row_filter = {
            "date_range": dict(date_range or {}),
            "entity_scope": dict(entity_scope or {}),
        }
        required_dimensions = _derive_required_dimensions(date_range, entity_scope, source_summaries)

        parsed = {
            "date_range": date_range,
            "entity_scope": entity_scope,
            "preferred_granularity": preferred_granularity,
            "merge_policy": merge_policy,
            "source_priority": source_priority,
            "must_include_fields": _extract_must_include_fields(raw_text, template_summary.get("core_fields", [])),
            "row_filter": row_filter,
            "preserve_matches": "auto",
            "required_dimensions": required_dimensions,
            "source_preference": list(source_priority),
            "notes": "",
            "confidence": 0.58,
            "must_follow": True,
            "raw_text": raw_text,
        }
        parsed["preserve_matches"] = _derive_preserve_matches(parsed)
        parsed["merge_policy"] = _derive_merge_policy_from_preserve(parsed["preserve_matches"], parsed["merge_policy"])

        # 方案C: Skip LLM refine when local rules already parsed the constraint
        # sufficiently.  LLM refine is only needed when rules produce "auto"
        # merge_policy AND no explicit date/entity scope was detected.
        _local_has_explicit_scope = bool(date_range) or bool(entity_scope.get("level")) or bool(entity_scope.get("include"))
        _local_policy_resolved = merge_policy not in ("auto", "")
        _skip_llm_refine = _local_has_explicit_scope or _local_policy_resolved

        if _skip_llm_refine:
            llm_payload = {}
        else:
            llm_payload = self._refine_constraints_with_llm(raw_text, parsed, template_summary, source_summaries)
        parsed = _merge_constraint_dicts(parsed, llm_payload)

        parsed.setdefault("row_filter", row_filter)
        parsed.setdefault("required_dimensions", required_dimensions)
        parsed.setdefault("source_preference", list(parsed.get("source_priority", []) or ["structured", "narrative"]))
        parsed.setdefault("preserve_matches", _derive_preserve_matches(parsed))
        parsed["merge_policy"] = _derive_merge_policy_from_preserve(parsed.get("preserve_matches", "auto"), parsed.get("merge_policy", "auto"))

        if not parsed.get("notes"):
            parsed["notes"] = self._build_local_constraint_note(parsed, template_summary, source_summaries)

        conflict = _build_conflict_payload(parsed, template_summary, source_summaries)
        return {
            "active": True,
            "raw_text": raw_text,
            "parsed": parsed,
            "summary_rows": _render_constraint_summary(parsed),
            "template_summary": template_summary,
            "source_summaries": source_summaries,
            "conflict": conflict,
        }

    def _build_local_constraint_note(
        self,
        parsed: Dict[str, Any],
        template_summary: Dict[str, Any],
        source_summaries: List[Dict[str, Any]],
    ) -> str:
        preserve_matches = str(parsed.get("preserve_matches", "") or "").strip()
        required_dimensions = list(parsed.get("required_dimensions", []) or [])

        if preserve_matches == "all_matching":
            if "date" in required_dimensions and not template_summary.get("supports_date_dimension"):
                return "系统会先按约束筛选符合条件的记录，并检查模板能否安全表达这些差异；不安全时会先提示你确认。"
            return "系统会先按约束筛选，再尽量保留所有符合条件的记录，并按来源优先级补齐缺失字段。"
        if preserve_matches == "latest_snapshot":
            return "系统会优先保留每个对象较新的结果，以更贴近当前模板结构。"
        if str(parsed.get("preferred_granularity", {}).get("entity", "") or "") == "country":
            return "系统会尽量按国家/地区维度整理结果。"
        if template_summary.get("supports_date_dimension"):
            return "系统会优先沿用模板现有维度组织结果。"
        if any(item.get("time_grain") in {"daily", "monthly", "yearly"} for item in source_summaries):
            return "检测到源数据带时间维度；如果模板不能安全表达这些差异，系统会先提醒你确认填写方式。"
        return "系统会在满足约束的前提下，优先选择更贴近模板结构的填写方式。"

    def _refine_constraints_with_llm(
        self,
        raw_text: str,
        parsed: Dict[str, Any],
        template_summary: Dict[str, Any],
        source_summaries: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        try:
            from services.llm_service import llm_service

            return llm_service.normalize_fill_constraints(
                raw_text=raw_text,
                existing_constraints=parsed,
                template_summary={
                    "core_fields": list(template_summary.get("core_fields", [])[:12]),
                    "headers": list(template_summary.get("headers", [])[:12]),
                    "entity_grain": template_summary.get("entity_grain", ""),
                    "time_grain": template_summary.get("time_grain", ""),
                    "supports_date_dimension": bool(template_summary.get("supports_date_dimension")),
                },
                source_summaries=[
                    {
                        "filename": item.get("filename", ""),
                        "file_type": item.get("file_type", ""),
                        "entity_grain": item.get("entity_grain", ""),
                        "time_grain": item.get("time_grain", ""),
                        "headers": list(item.get("headers", [])[:10]),
                    }
                    for item in source_summaries[:4]
                ],
                timeout_seconds=4.5,
            )
        except Exception:
            return {}


constraint_service = ConstraintService()
