from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional


PLAN_VERSION = 1


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _stable_digest(value: Any, length: int = 24) -> str:
    return hashlib.sha1(_canonical_json(value).encode("utf-8", errors="ignore")).hexdigest()[:length]


def build_file_signature(filename: str, content: bytes) -> Dict[str, Any]:
    raw = content or b""
    return {
        "filename": str(filename or ""),
        "size": len(raw),
        "sha1": hashlib.sha1(raw).hexdigest(),
    }


def build_source_signature(source_payloads: Optional[Iterable[Dict[str, Any]]] = None, doc_ids: Optional[Iterable[int]] = None) -> Dict[str, Any]:
    payloads = list(source_payloads or [])
    if payloads:
        files = [
            build_file_signature(str(item.get("filename", "") or ""), item.get("content", b""))
            for item in payloads
        ]
        files.sort(key=lambda item: (item["filename"], item["sha1"], item["size"]))
        return {"kind": "uploaded_files", "files": files}

    normalized_doc_ids = sorted({int(doc_id) for doc_id in (doc_ids or [])})
    return {"kind": "document_ids", "doc_ids": normalized_doc_ids}


def build_constraint_signature(raw_text: str, constraint_file: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    normalized_text = str(raw_text or "").strip()
    payload = {
        "text_sha1": hashlib.sha1(normalized_text.encode("utf-8", errors="ignore")).hexdigest(),
        "text_length": len(normalized_text),
    }
    if constraint_file and constraint_file.get("filename"):
        payload["filename"] = str(constraint_file.get("filename", "") or "")
    return payload


def build_context_signature(
    *,
    template_filename: str,
    template_content: bytes,
    source_payloads: Optional[Iterable[Dict[str, Any]]] = None,
    doc_ids: Optional[Iterable[int]] = None,
    raw_constraint_text: str = "",
    constraint_file: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "template": build_file_signature(template_filename, template_content),
        "sources": build_source_signature(source_payloads=source_payloads, doc_ids=doc_ids),
        "constraint": build_constraint_signature(raw_constraint_text, constraint_file),
    }


def _normalize_execution_choice(option: Dict[str, Any], parsed_constraints: Dict[str, Any]) -> Dict[str, Any]:
    option_fill_strategy = str(option.get("fill_strategy", "") or "").strip().lower()
    option_header_mode = str(option.get("header_match_mode", "") or "").strip().lower()
    option_merge_policy = str(option.get("merge_policy", "") or "").strip().lower()
    preserve_matches = str(parsed_constraints.get("preserve_matches", "") or "auto").strip().lower()

    if option_merge_policy == "combine_all_matching":
        preserve_matches = "all_matching"
    elif option_merge_policy == "latest_snapshot":
        preserve_matches = "latest_snapshot"
    elif option_fill_strategy == "detail_first":
        preserve_matches = "all_matching"
    elif option_fill_strategy == "latest_snapshot":
        preserve_matches = "latest_snapshot"

    merge_policy = option_merge_policy
    if merge_policy not in {"combine_all_matching", "latest_snapshot", "detail_first"}:
        if preserve_matches == "all_matching":
            merge_policy = "combine_all_matching"
        elif preserve_matches == "latest_snapshot":
            merge_policy = "latest_snapshot"
        else:
            merge_policy = "auto"

    fill_strategy = option_fill_strategy or "auto"
    if fill_strategy not in {"auto", "latest_snapshot", "detail_first", "partial_fill"}:
        fill_strategy = "auto"

    header_match_mode = option_header_mode or "expanded"
    if header_match_mode not in {"normal", "expanded"}:
        header_match_mode = "expanded"

    return {
        "fill_strategy": fill_strategy,
        "header_match_mode": header_match_mode,
        "merge_policy": merge_policy,
        "preserve_matches": preserve_matches if preserve_matches in {"all_matching", "latest_snapshot"} else "auto",
    }


def build_execution_plan(
    option: Dict[str, Any],
    *,
    parsed_constraints: Optional[Dict[str, Any]],
    context_signature: Dict[str, Any],
) -> Dict[str, Any]:
    parsed = dict(parsed_constraints or {})
    action = str(option.get("action", "") or "execute").strip().lower()
    normalized_choice = _normalize_execution_choice(option, parsed)

    payload = {
        "version": PLAN_VERSION,
        "option_id": str(option.get("id", "") or "auto"),
        "action": action,
        "execution": {
            "fill_strategy": normalized_choice["fill_strategy"],
            "header_match_mode": normalized_choice["header_match_mode"],
            "merge_policy": normalized_choice["merge_policy"],
        },
        "constraint_intent": {
            "active": bool(parsed.get("row_filter") or parsed.get("date_range") or parsed.get("entity_scope")),
            "row_filter": dict(parsed.get("row_filter") or {}),
            "preserve_matches": normalized_choice["preserve_matches"],
            "required_dimensions": list(parsed.get("required_dimensions", []) or []),
            "source_preference": list(parsed.get("source_preference", []) or parsed.get("source_priority", []) or []),
        },
        "context_signature": context_signature,
    }
    payload["plan_id"] = _stable_digest(payload)
    return payload


def attach_execution_plans(
    preview: Dict[str, Any],
    *,
    parsed_constraints: Optional[Dict[str, Any]],
    context_signature: Dict[str, Any],
) -> Dict[str, Any]:
    result = dict(preview or {})
    planned_options: List[Dict[str, Any]] = []
    for option in list(result.get("options", []) or []):
        if not isinstance(option, dict):
            continue
        enriched = dict(option)
        execution_plan = build_execution_plan(
            enriched,
            parsed_constraints=parsed_constraints,
            context_signature=context_signature,
        )
        enriched["plan_id"] = execution_plan["plan_id"]
        enriched["execution_plan"] = execution_plan
        planned_options.append(enriched)

    result["options"] = planned_options
    recommended_option_id = str(result.get("recommended_option_id", "") or "").strip()
    recommended_plan_id = ""
    for option in planned_options:
        if option.get("id") == recommended_option_id:
            recommended_plan_id = str(option.get("plan_id", "") or "")
            break
    result["recommended_plan_id"] = recommended_plan_id
    return result


def validate_execution_plan(plan: Dict[str, Any], *, context_signature: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(plan, dict):
        raise ValueError("执行计划格式无效，请重新选择填写方式。")

    candidate = dict(plan)
    plan_id = str(candidate.pop("plan_id", "") or "").strip()
    if not plan_id:
        raise ValueError("执行计划缺少 plan_id，请重新选择填写方式。")
    if int(candidate.get("version", 0) or 0) != PLAN_VERSION:
        raise ValueError("执行计划版本已过期，请重新选择填写方式。")
    if dict(candidate.get("context_signature", {}) or {}) != dict(context_signature or {}):
        raise ValueError("当前文件或约束已变化，请重新分析并选择填写方式。")

    expected_id = _stable_digest(candidate)
    if expected_id != plan_id:
        raise ValueError("执行计划校验失败，请重新选择填写方式。")

    candidate["plan_id"] = plan_id
    return candidate
