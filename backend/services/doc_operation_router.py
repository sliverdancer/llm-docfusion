"""
Routing and execution helpers for document editor operations.
"""
from __future__ import annotations

import html as html_module
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from lxml import etree
from lxml import html as lxml_html

from config import (
    DOC_OP_CONTEXT_SAFETY_MARGIN_TOKENS,
    DOC_OP_LLM_MAX_OUTPUT_TOKENS,
    DOC_OP_MIN_OUTPUT_RESERVE_TOKENS,
    DOC_OP_MODEL_CONTEXT_LIMIT,
    DOC_OP_OUTPUT_GROWTH_RATIO,
)
from services.doc_translation_service import (
    TRANSLATE_BATCH_INPUT_CHARS as DOC_TRANSLATE_BATCH_INPUT_CHARS,
    TRANSLATE_BATCH_MAX_SEGMENTS as DOC_TRANSLATE_BATCH_MAX_SEGMENTS,
    TRANSLATE_FAST_TIMEOUT_SECONDS as DOC_TRANSLATE_FAST_TIMEOUT_SECONDS,
    TRANSLATE_MAX_WORKERS as DOC_TRANSLATE_MAX_WORKERS,
    TRANSLATE_SEGMENT_MAX_CHARS as DOC_TRANSLATE_SEGMENT_MAX_CHARS,
    TranslationBlock,
    build_translation_batches as build_translation_batches_service,
    build_translation_segments as build_translation_segments_service,
    translate_blocks_to_panel as translate_blocks_to_panel_service,
    translate_segments_in_batches as translate_segments_in_batches_service,
)
from services.llm_service import llm_service

LOCAL_FORMAT = "local_format"
LLM_PATCH = "llm_patch"
FULL_REWRITE = "full_rewrite"

LOCAL_SCOPE_HINT = "本地格式化可直接执行。"
LONG_DOC_SELECTION_HINT = "文档较长，请先选中目标段落再执行该类 AI 操作。"
PATCH_FAILURE_HINT = "AI 未生成可应用的块级修改，请换个更具体的描述后重试。"

_BLOCK_TAGS = {
    "blockquote",
    "div",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "table",
    "ul",
}
_ENTITY_MODIFIERS = {"地名", "人名", "机构", "单位", "城市", "省份", "国家", "日期", "时间", "组织", "公司", "学校"}
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_ROUTE_PATTERN_MAP = {
    "summary": [r"总结", r"摘要", r"概括", r"小结", r"summar"],
    "translate": [r"翻译", r"译成", r"英文", r"英语", r"中文"],
    "rewrite": [r"润色", r"改写", r"重写", r"优化表达", r"调整措辞"],
    "expand": [r"扩写", r"丰富", r"展开"],
    "shorten": [r"缩写", r"精简", r"压缩"],
    "extract": [r"提取", r"列出", r"汇总"],
    "delete": [r"删除", r"去掉", r"移除", r"去除", r"清除", r"remove"],
}
_FONT_FAMILY_PATTERNS = {
    "timesnewroman": "Times New Roman",
    "arial": "Arial",
    "微软雅黑": "微软雅黑",
    "宋体": "宋体",
    "黑体": "黑体",
    "楷体": "楷体",
    "仿宋": "仿宋",
}
_COLOR_PATTERNS = {
    "red": [r"标红", r"红色", r"标为红"],
    "blue": [r"标蓝", r"蓝色", r"标为蓝"],
    "green": [r"标绿", r"绿色", r"标为绿"],
    "purple": [r"紫色", r"标紫", r"标为紫"],
    "orange": [r"橙色", r"橘色", r"标橙"],
}
_COLOR_VALUES = {
    "red": "#D92D20",
    "blue": "#175CD3",
    "green": "#027A48",
    "purple": "#7A5AF8",
    "orange": "#C4320A",
}
_LOCAL_STYLE_ACTIONS = {"bold", "italic", "underline", "color", "font_size", "font_family", "align", "trim_whitespace"}
_DOC_OP_CLASSIFIER_TIMEOUT_SECONDS = 8.0
_PATCH_BATCH_INPUT_TOKENS = 1800
_SHORT_DOC_FULL_REWRITE_TOKENS = 2400
_LONG_DOC_PATCH_SELECTION_TOKENS = 5200
_TRANSLATE_BATCH_INPUT_CHARS = DOC_TRANSLATE_BATCH_INPUT_CHARS
_TRANSLATE_SEGMENT_MAX_CHARS = DOC_TRANSLATE_SEGMENT_MAX_CHARS
_TRANSLATE_BATCH_MAX_SEGMENTS = DOC_TRANSLATE_BATCH_MAX_SEGMENTS
_TRANSLATE_MAX_WORKERS = DOC_TRANSLATE_MAX_WORKERS
_TRANSLATE_FAST_TIMEOUT_SECONDS = DOC_TRANSLATE_FAST_TIMEOUT_SECONDS
_ASYNC_TRANSLATE_BATCH_THRESHOLD = 6
_ASYNC_TRANSLATE_SEGMENT_THRESHOLD = 32
_ASYNC_PATCH_BATCH_THRESHOLD = 4
_ASYNC_PATCH_BLOCK_THRESHOLD = 48
_MONEY_EXPRESSION_PATTERN = re.compile(
    r"(?<!\d)(?:人民币)?(?:约|近|超|超过|不少于|至少|达|达到|共|约为|为)?"
    r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:万亿元人民币|亿元人民币|万元人民币|万亿元|亿元|万元|元|亿美元|美元|欧元|英镑|日元)"
)
_NUMBER_EXPRESSION_PATTERN = re.compile(
    r"(?<!\d)(?:约|近|超|超过|不少于|至少|达|达到|共|约为|为)?"
    r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:万亿元人民币|亿元人民币|万元人民币|万亿元|亿元|万元|元|亿美元|美元|欧元|英镑|日元|万人次|亿人次|万人|亿人|万户|万份|亿份|万件|亿件|万台|亿台|万家|亿家|万公里|亿公里|平方公里|公里|吨|万吨|亿吨|万亩|亿亩|小时|天|年|月|日|例|起|次|家|个|人|%|‰|万|亿)"
)
_AMOUNT_HINT_TOKENS = ("金额", "数值", "数字", "价格", "费用", "收入", "支出", "预算", "工资", "成本", "gdp")


@dataclass
class DocOpPlan:
    route: str
    scope: str
    actions: List[str] = field(default_factory=list)
    style: Dict[str, str] = field(default_factory=dict)
    semantic_action: str = ""
    reason: str = ""
    parser_source: str = "heuristic"
    requires_selection: bool = False
    user_hint: str = ""


@dataclass
class DocOpExecutionResult:
    html: str
    route: str
    scope: str
    reason: str
    parser_source: str
    requires_selection: bool = False
    user_hint: str = ""
    changed_blocks: int = 0
    result_mode: str = "document"
    result_title: str = ""
    result_html: str = ""


@dataclass
class DocOpExecutionHint:
    run_async: bool = False
    reason: str = ""
    estimated_batches: int = 0
    estimated_segments: int = 0


@dataclass
class BlockRecord:
    index: int
    element: object
    tag: str
    text: str
    html: str


class DocOpRouteError(ValueError):
    """Raised for user-facing route errors."""


def estimate_token_count(text: str) -> int:
    content = str(text or "")
    if not content:
        return 0
    ascii_chars = sum(1 for ch in content if ch.isascii())
    non_ascii_chars = len(content) - ascii_chars
    return non_ascii_chars + (ascii_chars + 3) // 4


def resolve_doc_op_budget(html_content: str, prompt_text: str) -> int:
    html_tokens = estimate_token_count(html_content)
    prompt_tokens = estimate_token_count(prompt_text)
    output_reserve_tokens = max(
        DOC_OP_MIN_OUTPUT_RESERVE_TOKENS,
        int((html_tokens * DOC_OP_OUTPUT_GROWTH_RATIO) + 0.9999),
    )
    if output_reserve_tokens > DOC_OP_LLM_MAX_OUTPUT_TOKENS:
        raise DocOpRouteError("文档过长，请缩小范围后再执行 AI 操作。")
    total_budget = prompt_tokens + output_reserve_tokens + DOC_OP_CONTEXT_SAFETY_MARGIN_TOKENS
    if total_budget > DOC_OP_MODEL_CONTEXT_LIMIT:
        raise DocOpRouteError("文档过长，请缩小范围后再执行 AI 操作。")
    return output_reserve_tokens


def build_doc_op_prompt(instruction: str, html_content: str, selection_text: str = "") -> str:
    parts = [f"Current HTML:\n{html_content}", f"Instruction:\n{instruction.strip()}"]
    if selection_text.strip():
        parts.insert(1, f"Selected text:\n{selection_text.strip()}")
    return "\n\n".join(parts)


def plan_doc_operation(
    instruction: str,
    html_content: str,
    selection_text: str = "",
    llm_timeout_seconds: float = 18.0,
    llm_max_retries: int = 0,
) -> DocOpPlan:
    normalized_instruction = _normalize_instruction(instruction)
    root = _parse_html_root(html_content)
    heuristic_plan = _heuristic_plan(normalized_instruction, selection_text)
    llm_plan = _llm_plan(
        instruction=instruction,
        selection_text=selection_text,
        html_token_estimate=estimate_token_count(html_content),
        block_count=len(_collect_block_records(root)),
        timeout_seconds=min(llm_timeout_seconds, _DOC_OP_CLASSIFIER_TIMEOUT_SECONDS),
        max_retries=llm_max_retries,
    )
    plan = _merge_plans(heuristic_plan, llm_plan, normalized_instruction)
    return _finalize_plan(plan, html_content, selection_text)


def execute_doc_operation_plan(
    instruction: str,
    html_content: str,
    selection_text: str = "",
    llm_timeout_seconds: float = 18.0,
    llm_max_retries: int = 0,
    plan: Optional[DocOpPlan] = None,
    session_factory=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> DocOpExecutionResult:
    plan = plan or plan_doc_operation(
        instruction=instruction,
        html_content=html_content,
        selection_text=selection_text,
        llm_timeout_seconds=llm_timeout_seconds,
        llm_max_retries=llm_max_retries,
    )
    return _execute_doc_operation_with_plan(
        instruction=instruction,
        html_content=html_content,
        selection_text=selection_text,
        plan=plan,
        llm_timeout_seconds=llm_timeout_seconds,
        llm_max_retries=llm_max_retries,
        session_factory=session_factory,
        progress_callback=progress_callback,
    )


def plan_doc_operation_with_execution_hint(
    instruction: str,
    html_content: str,
    selection_text: str = "",
    llm_timeout_seconds: float = 18.0,
    llm_max_retries: int = 0,
) -> tuple[DocOpPlan, DocOpExecutionHint]:
    plan = plan_doc_operation(
        instruction=instruction,
        html_content=html_content,
        selection_text=selection_text,
        llm_timeout_seconds=llm_timeout_seconds,
        llm_max_retries=llm_max_retries,
    )
    return plan, _estimate_execution_hint(
        instruction=instruction,
        html_content=html_content,
        selection_text=selection_text,
        plan=plan,
    )


def resolve_doc_operation_result_mode(plan: DocOpPlan, instruction: str) -> str:
    return "side_panel" if _should_render_result_panel(plan, instruction) else "document"


def _execute_doc_operation_with_plan(
    instruction: str,
    html_content: str,
    selection_text: str,
    plan: DocOpPlan,
    llm_timeout_seconds: float,
    llm_max_retries: int,
    session_factory=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> DocOpExecutionResult:
    if plan.requires_selection and not selection_text.strip():
        raise DocOpRouteError(plan.user_hint or LONG_DOC_SELECTION_HINT)

    result_mode = "document"
    result_title = ""
    result_html = ""

    if _should_render_result_panel(plan, instruction):
        result_title, result_html = _build_result_panel(
            instruction=instruction,
            html_content=html_content,
            selection_text=selection_text,
            plan=plan,
            timeout_seconds=llm_timeout_seconds,
            max_retries=llm_max_retries,
            session_factory=session_factory,
            progress_callback=progress_callback,
        )
        html = html_content
        changed_blocks = 0
        result_mode = "side_panel"
        if not plan.user_hint or "patch" in plan.user_hint.lower():
            plan.user_hint = "结果已生成到右下结果窗口，原文未改动。"
    elif plan.route == LOCAL_FORMAT:
        html, changed_blocks = _apply_local_format(html_content, selection_text, plan)
    elif plan.route == LLM_PATCH:
        try:
            html, changed_blocks = _apply_llm_patch(
                instruction=instruction,
                html_content=html_content,
                selection_text=selection_text,
                plan=plan,
                timeout_seconds=llm_timeout_seconds,
                max_retries=llm_max_retries,
            )
        except DocOpRouteError:
            # LLM patch 失败 → 尝试 full_rewrite 降级（仅短文档）
            if estimate_token_count(html_content) <= _SHORT_DOC_FULL_REWRITE_TOKENS:
                logging.getLogger(__name__).info(
                    "LLM patch failed, falling back to full_rewrite for short doc"
                )
                html, changed_blocks = _apply_full_rewrite(
                    instruction=instruction,
                    html_content=html_content,
                    selection_text=selection_text,
                    timeout_seconds=llm_timeout_seconds,
                    max_retries=llm_max_retries,
                )
                plan.route = FULL_REWRITE
                plan.reason += " Patch failed, fell back to full rewrite."
                plan.user_hint = "已自动降级为整文改写。"
            else:
                raise
    else:
        html, changed_blocks = _apply_full_rewrite(
            instruction=instruction,
            html_content=html_content,
            selection_text=selection_text,
            timeout_seconds=llm_timeout_seconds,
            max_retries=llm_max_retries,
        )

    return DocOpExecutionResult(
        html=html,
        route=plan.route,
        scope=plan.scope,
        reason=plan.reason,
        parser_source=plan.parser_source,
        requires_selection=plan.requires_selection,
        user_hint=plan.user_hint,
        changed_blocks=changed_blocks,
        result_mode=result_mode,
        result_title=result_title,
        result_html=result_html,
    )


def _estimate_execution_hint(
    instruction: str,
    html_content: str,
    selection_text: str,
    plan: DocOpPlan,
) -> DocOpExecutionHint:
    if plan.route == LOCAL_FORMAT:
        return DocOpExecutionHint()

    blocks = _collect_block_records(_parse_html_root(html_content))
    if not blocks:
        return DocOpExecutionHint()

    target_indexes = _select_target_blocks(blocks, plan.scope, selection_text)
    if not target_indexes:
        target_indexes = [record.index for record in blocks]

    if _should_render_result_panel(plan, instruction) and plan.semantic_action == "translate":
        segments = _build_translation_segments(blocks, target_indexes)
        batches = _build_translation_batches(segments)
        if (
            len(batches) >= _ASYNC_TRANSLATE_BATCH_THRESHOLD
            or len(segments) >= _ASYNC_TRANSLATE_SEGMENT_THRESHOLD
        ):
            return DocOpExecutionHint(
                run_async=True,
                reason="长文翻译已转为后台任务，完成后自动返回结果。",
                estimated_batches=len(batches),
                estimated_segments=len(segments),
            )
        return DocOpExecutionHint()

    if plan.route == LLM_PATCH:
        batches = _build_patch_batches(blocks, target_indexes, _PATCH_BATCH_INPUT_TOKENS)
        if plan.scope == "whole_document" and (
            len(batches) >= _ASYNC_PATCH_BATCH_THRESHOLD
            or len(target_indexes) >= _ASYNC_PATCH_BLOCK_THRESHOLD
        ):
            return DocOpExecutionHint(
                run_async=True,
                reason="全文 AI 修改已转为后台任务，完成后会自动刷新结果。",
                estimated_batches=len(batches),
            )

    return DocOpExecutionHint()


def _normalize_instruction(instruction: str) -> str:
    value = str(instruction or "").strip().lower()
    value = re.sub(r"\s+", "", value)
    return value


def _heuristic_plan(normalized_instruction: str, selection_text: str) -> DocOpPlan:
    actions: List[str] = []
    style: Dict[str, str] = {}
    semantic_action = ""
    scope = _detect_scope(normalized_instruction, selection_text)

    if any(pattern in normalized_instruction for pattern in ("加粗", "粗体", "bold")):
        actions.append("bold")
        style["font-weight"] = "700"
    if any(pattern in normalized_instruction for pattern in ("斜体", "italic")):
        actions.append("italic")
        style["font-style"] = "italic"
    if any(pattern in normalized_instruction for pattern in ("下划线", "underline")):
        actions.append("underline")
        style["text-decoration"] = "underline"

    align_value = _detect_alignment(normalized_instruction)
    if align_value:
        actions.append("align")
        style["text-align"] = align_value

    font_family = _detect_font_family(normalized_instruction)
    if font_family:
        actions.append("font_family")
        style["font-family"] = font_family

    font_size = _detect_font_size(normalized_instruction)
    if font_size:
        actions.append("font_size")
        style["font-size"] = font_size

    color_value = _detect_color(normalized_instruction)
    if color_value and scope == "numbers":
        actions.append("color")
        style["number-color"] = color_value
    elif color_value:
        actions.append("color")
        style["color"] = color_value

    if _mentions_image_whitespace(normalized_instruction):
        actions.append("trim_whitespace")
        scope = "images"

    # “清除空白段落” — 删除空白块（不涉及图片）
    if _mentions_blank_paragraphs(normalized_instruction):
        return DocOpPlan(
            route=LLM_PATCH,
            scope="blank_paragraphs",
            actions=[],
            style={},
            semantic_action="delete",
            reason="Heuristic detected blank paragraph removal.",
            parser_source="heuristic",
            user_hint="将清除文档中的空白段落。",
        )

    semantic_action = _detect_semantic_action(normalized_instruction)

    if actions:
        return DocOpPlan(
            route=LOCAL_FORMAT,
            scope=scope,
            actions=_dedupe_preserve_order(actions),
            style=style,
            semantic_action=semantic_action if semantic_action in {"summary", "extract"} else "",
            reason="Heuristic parser matched deterministic formatting actions.",
            parser_source="heuristic",
            user_hint=LOCAL_SCOPE_HINT,
        )

    route = LLM_PATCH if semantic_action else FULL_REWRITE
    if semantic_action in {"rewrite", "translate", "expand", "shorten"} and scope == "whole_document":
        route = LLM_PATCH
    if semantic_action in {"summary", "extract"} and scope in {"document_end", "selected_text"}:
        route = LLM_PATCH

    return DocOpPlan(
        route=route,
        scope=scope,
        actions=[],
        style={},
        semantic_action=semantic_action,
        reason="Heuristic parser matched semantic editing intent." if semantic_action else "Heuristic parser fell back to rewrite.",
        parser_source="heuristic",
    )


def _llm_plan(
    instruction: str,
    selection_text: str,
    html_token_estimate: int,
    block_count: int,
    timeout_seconds: float,
    max_retries: int,
) -> Optional[DocOpPlan]:
    try:
        result = llm_service.classify_doc_operation_instruction(
            instruction=instruction,
            selection_text=selection_text,
            html_token_estimate=html_token_estimate,
            block_count=block_count,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
    except Exception:
        return None
    if not result:
        return None

    route = str(result.get("route", "") or "").strip()
    if route not in {LOCAL_FORMAT, LLM_PATCH, FULL_REWRITE}:
        route = ""
    scope = str(result.get("scope", "") or "").strip() or "whole_document"
    style = result.get("style", {}) or {}
    if not isinstance(style, dict):
        style = {}
    actions = [str(item).strip() for item in result.get("actions", []) if str(item).strip()]
    semantic_action = str(result.get("semantic_action", "") or "").strip()
    return DocOpPlan(
        route=route or LLM_PATCH,
        scope=scope,
        actions=actions,
        style={str(k): str(v) for k, v in style.items() if str(k)},
        semantic_action=semantic_action,
        reason=str(result.get("reason", "") or "").strip() or "LLM-assisted route classification.",
        parser_source="llm",
        requires_selection=bool(result.get("requires_selection", False)),
        user_hint=str(result.get("user_hint", "") or "").strip(),
    )


def _merge_plans(heuristic_plan: DocOpPlan, llm_plan: Optional[DocOpPlan], normalized_instruction: str = "") -> DocOpPlan:
    # 1. LLM 失败 → heuristic 兜底
    if not llm_plan:
        return heuristic_plan

    # 2a. heuristic 有明确的语义操作 + 专用 scope → heuristic 优先
    #     (例如: delete + blank_paragraphs, 不应被 LLM 覆盖为 local_format)
    if heuristic_plan.route == LLM_PATCH and heuristic_plan.semantic_action and heuristic_plan.scope not in {"whole_document", ""}:
        heuristic_plan.reason += f" LLM hint: {llm_plan.reason}"
        heuristic_plan.parser_source = "hybrid"
        return heuristic_plan

    # 2b. heuristic 检测到纯格式 action 且无实体修饰词 → heuristic 优先（快速+确定）
    if heuristic_plan.route == LOCAL_FORMAT and heuristic_plan.actions:
        has_entity_modifier = any(m in normalized_instruction for m in _ENTITY_MODIFIERS)
        if has_entity_modifier and "color" in heuristic_plan.actions:
            # 实体修饰词 + 颜色操作 → 实体高亮（LLM NER + 本地着色）
            entity_type = next((m for m in _ENTITY_MODIFIERS if m in normalized_instruction), "实体")
            heuristic_plan.scope = "entity_highlight"
            heuristic_plan.style["entity_type"] = entity_type
            heuristic_plan.reason += f" Entity highlighting: {entity_type}. LLM hint: {llm_plan.reason}"
            heuristic_plan.parser_source = "hybrid"
            heuristic_plan.user_hint = f"将使用 AI 识别文档中的{entity_type}并标色。"
            return heuristic_plan
        if not has_entity_modifier and llm_plan.route == LOCAL_FORMAT:
            # 两者都说 local_format，用 heuristic 的 style/actions
            heuristic_plan.reason += f" LLM confirmed: {llm_plan.reason}"
            heuristic_plan.parser_source = "hybrid"
            return heuristic_plan
        if not has_entity_modifier and not heuristic_plan.semantic_action:
            # Keep pure formatting deterministic even if the classifier drifts.
            heuristic_plan.reason += f" LLM hint: {llm_plan.reason}"
            heuristic_plan.parser_source = "hybrid"
            return heuristic_plan

    # 3. LLM 判定需要 AI 处理 → 信任 LLM
    if llm_plan.route in {LLM_PATCH, FULL_REWRITE}:
        if heuristic_plan.style:
            llm_plan.style.update(heuristic_plan.style)
        if heuristic_plan.semantic_action and not llm_plan.semantic_action:
            llm_plan.semantic_action = heuristic_plan.semantic_action
        if heuristic_plan.scope != "whole_document" and llm_plan.scope == "whole_document":
            llm_plan.scope = heuristic_plan.scope
        llm_plan.parser_source = "hybrid"
        return llm_plan

    # 4. LLM 判定 local_format → 使用 LLM 的分类 + heuristic 的补充
    if llm_plan.route == LOCAL_FORMAT:
        if not llm_plan.actions and heuristic_plan.actions:
            llm_plan.actions = heuristic_plan.actions
            llm_plan.style = heuristic_plan.style
        if not llm_plan.user_hint:
            llm_plan.user_hint = LOCAL_SCOPE_HINT
        llm_plan.parser_source = "hybrid"
        return llm_plan

    # 5. 其他情况 → 信任 LLM
    if heuristic_plan.semantic_action and not llm_plan.semantic_action:
        llm_plan.semantic_action = heuristic_plan.semantic_action
    llm_plan.parser_source = "hybrid"
    return llm_plan


def _finalize_plan(plan: DocOpPlan, html_content: str, selection_text: str) -> DocOpPlan:
    html_tokens = estimate_token_count(html_content)
    has_selection = bool(selection_text.strip())

    if plan.route == FULL_REWRITE and html_tokens > _SHORT_DOC_FULL_REWRITE_TOKENS:
        if plan.semantic_action:
            plan.route = LLM_PATCH
            plan.reason = f"{plan.reason} Routed to block patch because the document is too large for a safe whole-document rewrite.".strip()
        else:
            plan.requires_selection = True
            plan.user_hint = LONG_DOC_SELECTION_HINT
            plan.reason = f"{plan.reason} Whole-document rewrite is disabled for larger documents without a selection.".strip()

    # 短文档不需要强制选区 — 可以 full_rewrite 降级处理
    if plan.requires_selection and not has_selection and html_tokens <= _SHORT_DOC_FULL_REWRITE_TOKENS:
        plan.requires_selection = False
        if plan.user_hint and plan.user_hint != LONG_DOC_SELECTION_HINT:
            plan.user_hint = ""  # 清除 LLM 的"需要选区"提示

    # Whole-document llm_patch requests are processed in batches, so they should
    # not be blocked by stale classifier hints that still ask for a manual selection.
    if not has_selection and plan.route == LLM_PATCH and plan.scope == "whole_document":
        plan.requires_selection = False
        if plan.user_hint == LONG_DOC_SELECTION_HINT or (
            plan.user_hint and ("选中" in plan.user_hint or "选择" in plan.user_hint)
        ):
            plan.user_hint = ""

    if plan.route != LOCAL_FORMAT and not plan.user_hint:
        if plan.requires_selection:
            plan.user_hint = LONG_DOC_SELECTION_HINT
        elif plan.route == LLM_PATCH:
            plan.user_hint = "AI 将按块级 patch 执行，尽量只修改目标段落。"
        elif plan.route == FULL_REWRITE:
            plan.user_hint = "当前请求会对短文档执行整文改写。"
    return plan


def _detect_scope(normalized_instruction: str, selection_text: str) -> str:
    if selection_text.strip() and any(token in normalized_instruction for token in ("选中", "所选", "当前选中")):
        return "selected_text"
    if any(token in normalized_instruction for token in ("标题", "heading", "标题行")):
        return "heading"
    if any(token in normalized_instruction for token in ("第一段", "首段", "首个段落")):
        return "first_paragraph"
    if any(token in normalized_instruction for token in ("数字", "数值", "金额")):
        return "numbers"
    if any(token in normalized_instruction for token in ("图片", "图像", "img")):
        return "images"
    if any(token in normalized_instruction for token in ("表格", "table")):
        return "tables"
    if any(token in normalized_instruction for token in ("文末", "末尾", "结尾", "最后")):
        return "document_end"
    if selection_text.strip():
        return "selected_text"
    return "whole_document"


def _detect_alignment(normalized_instruction: str) -> str:
    if any(token in normalized_instruction for token in ("居中", "置中", "center")):
        return "center"
    if any(token in normalized_instruction for token in ("右对齐", "靠右", "right")):
        return "right"
    if any(token in normalized_instruction for token in ("左对齐", "靠左", "left")):
        return "left"
    if any(token in normalized_instruction for token in ("两端对齐", "justify")):
        return "justify"
    return ""


def _detect_font_family(normalized_instruction: str) -> str:
    for token, family in _FONT_FAMILY_PATTERNS.items():
        if token in normalized_instruction:
            return family
    return ""


def _detect_font_size(normalized_instruction: str) -> str:
    match = re.search(r"(\d+(?:\.\d+)?)(?:pt|px|号)", normalized_instruction)
    if not match:
        return ""
    size = match.group(1)
    return f"{size}pt"


def _detect_color(normalized_instruction: str) -> str:
    for color_name, patterns in _COLOR_PATTERNS.items():
        if any(re.search(pattern, normalized_instruction) for pattern in patterns):
            return _COLOR_VALUES[color_name]
    return ""


def _detect_semantic_action(normalized_instruction: str) -> str:
    for action, patterns in _ROUTE_PATTERN_MAP.items():
        if any(re.search(pattern, normalized_instruction) for pattern in patterns):
            return action
    return ""


def _mentions_image_whitespace(normalized_instruction: str) -> bool:
    return (
        ("图片" in normalized_instruction or "图像" in normalized_instruction or "img" in normalized_instruction)
        and any(token in normalized_instruction for token in ("空格", "空白", "空行", "留白", "间距", "去除"))
    )


def _mentions_blank_paragraphs(normalized_instruction: str) -> bool:
    """Detect requests to remove/clear blank paragraphs (not image-related)."""
    has_blank_word = any(token in normalized_instruction for token in ("空白", "空行", "空段", "空的"))
    has_paragraph_word = any(token in normalized_instruction for token in ("段落", "段", "行"))
    has_delete_word = any(token in normalized_instruction for token in ("清除", "删除", "去掉", "移除", "去除", "清理"))
    return has_blank_word and (has_paragraph_word or has_delete_word)


def _should_render_result_panel(plan: DocOpPlan, instruction: str) -> bool:
    normalized_instruction = _normalize_instruction(instruction)
    if plan.semantic_action == "translate":
        return True
    return plan.semantic_action == "extract" and (
        plan.scope == "numbers" or any(token in normalized_instruction for token in _AMOUNT_HINT_TOKENS)
    )


def _build_result_panel(
    instruction: str,
    html_content: str,
    selection_text: str,
    plan: DocOpPlan,
    timeout_seconds: float,
    max_retries: int,
    session_factory=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> tuple[str, str]:
    root = _parse_html_root(html_content)
    blocks = _collect_block_records(root)
    if not blocks:
        raise DocOpRouteError("未找到可处理的文档内容。")

    target_indexes = _select_target_blocks(blocks, plan.scope, selection_text)
    if not target_indexes:
        target_indexes = [record.index for record in blocks]

    if plan.semantic_action == "translate":
        return _build_translate_result_panel(
            instruction=instruction,
            selection_text=selection_text,
            blocks=blocks,
            target_indexes=target_indexes,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            session_factory=session_factory,
            progress_callback=progress_callback,
        )
    return _build_extract_result_panel(instruction=instruction, blocks=blocks, target_indexes=target_indexes)


def _build_translate_result_panel(
    instruction: str,
    selection_text: str,
    blocks: List[BlockRecord],
    target_indexes: List[int],
    timeout_seconds: float,
    max_retries: int,
) -> tuple[str, str]:
    segments = _build_translation_segments(blocks, target_indexes)
    if not segments:
        raise DocOpRouteError("未找到可翻译的文本内容。")

    translated_map = _translate_segments_in_batches(
        instruction=instruction,
        selection_text=selection_text,
        segments=segments,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )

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
            translated = _normalize_space(translated_map.get(str(segment["id"]), ""))
            if translated:
                translated_parts.append(translated)
        combined = " ".join(translated_parts).strip()
        if not combined:
            continue
        tag = blocks[index].tag if blocks[index].tag in _HEADING_TAGS else "p"
        translated_blocks.append(f"<{tag}>{html_module.escape(combined)}</{tag}>")

    if not translated_blocks:
        raise DocOpRouteError("未生成可用的译文，请重试。")

    title = "英文翻译结果（选中内容）" if selection_text.strip() else "英文翻译结果"
    summary = (
        '<div class="doc-generated-summary">'
        "已按段落分块翻译，结果显示在独立窗口中，原文未改动。"
        "</div>"
    )
    body = f'<div class="doc-generated-translation">{"".join(translated_blocks)}</div>'
    return title, summary + body


def _build_translation_segments(blocks: List[BlockRecord], target_indexes: List[int]) -> List[Dict[str, object]]:
    segments: List[Dict[str, object]] = []
    for index in target_indexes:
        if not (0 <= index < len(blocks)):
            continue
        block = blocks[index]
        pieces = _extract_translation_scan_pieces(block)
        if not pieces:
            continue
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


def _extract_translation_scan_pieces(block: BlockRecord) -> List[str]:
    if block.tag == "table":
        rows = []
        for row in block.element.xpath(".//tr"):
            cells = [
                _normalize_space(cell.text_content())
                for cell in row.xpath("./th|./td")
                if _normalize_space(cell.text_content())
            ]
            if cells:
                row_text = " | ".join(cells)
                rows.extend(_split_text_for_translation(row_text, _TRANSLATE_SEGMENT_MAX_CHARS))
        if rows:
            return rows
    text = _normalize_space(block.text)
    if not text:
        return []
    return _split_text_for_translation(text, _TRANSLATE_SEGMENT_MAX_CHARS)


def _split_text_for_translation(text: str, max_chars: int) -> List[str]:
    normalized = _normalize_space(text)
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


def _translate_segments_in_batches(
    instruction: str,
    selection_text: str,
    segments: List[Dict[str, object]],
    timeout_seconds: float,
    max_retries: int,
) -> Dict[str, str]:
    batches = _build_translation_batches(segments)
    if not batches:
        return {}

    translated: Dict[str, str] = {}

    def _request_translation_map(batch_segments: List[Dict[str, object]]) -> Dict[str, str]:
        items = [{"id": str(segment["id"]), "text": str(segment["text"])} for segment in batch_segments]
        prompt = (
            "Translate each item into natural English.\n\n"
            "Rules:\n"
            "- Return JSON only.\n"
            "- Keep every id exactly once.\n"
            "- Do not omit any item.\n"
            "- Translate only the text value, without explanations or markdown.\n"
            "- Preserve numbers, dates, names, and units accurately.\n"
            "- Keep a concise business-document tone.\n\n"
            f"Original instruction:\n{instruction.strip()}\n\n"
            f"Selected text reference:\n{selection_text[:400].strip()}\n\n"
            f"Items:\n{json.dumps(items, ensure_ascii=False)}\n\n"
            'Return JSON like: {"items":[{"id":"0-0","translation":"..."}, {"id":"0-1","translation":"..."}]}'
        )
        max_tokens = max(
            700,
            min(
                2600,
                int(estimate_token_count(" ".join(item["text"] for item in items)) * 1.8) + 200,
            ),
        )
        raw = llm_service.chat_messages(
            messages=[
                {
                    "role": "system",
                    "content": "You are a professional Chinese-to-English translator. Return JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            max_tokens=max_tokens,
            timeout_seconds=min(timeout_seconds, _TRANSLATE_FAST_TIMEOUT_SECONDS),
            max_retries=max_retries,
            prefer_fast=True,
        )
        parsed = llm_service._parse_json_object(raw)
        payload = parsed.get("items", []) if isinstance(parsed, dict) else []
        result: Dict[str, str] = {}
        if isinstance(payload, list):
            for item in payload:
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id", "") or "").strip()
                translation = _normalize_space(item.get("translation", ""))
                if item_id and translation:
                    result[item_id] = translation
        return result

    def _translate_batch(batch_segments: List[Dict[str, object]]) -> Dict[str, str]:
        try:
            batch_result = _request_translation_map(batch_segments)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "translation batch request failed for %s items; retrying smaller chunks: %s",
                len(batch_segments),
                exc,
            )
            if len(batch_segments) > 1:
                midpoint = max(1, len(batch_segments) // 2)
                merged: Dict[str, str] = {}
                merged.update(_translate_batch(batch_segments[:midpoint]))
                merged.update(_translate_batch(batch_segments[midpoint:]))
                return merged
            raise DocOpRouteError("AI 翻译请求超时，请重试或缩小范围。") from exc
        missing_segments = [
            segment for segment in batch_segments if str(segment["id"]) not in batch_result
        ]
        if not missing_segments:
            return batch_result

        logging.getLogger(__name__).warning(
            "translation batch missing %s/%s items; retrying smaller chunks",
            len(missing_segments),
            len(batch_segments),
        )

        if len(missing_segments) == len(batch_segments) and len(batch_segments) > 1:
            midpoint = max(1, len(batch_segments) // 2)
            merged: Dict[str, str] = {}
            merged.update(_translate_batch(batch_segments[:midpoint]))
            merged.update(_translate_batch(batch_segments[midpoint:]))
            return merged

        if missing_segments:
            try:
                repaired = _request_translation_map(missing_segments)
                batch_result.update(repaired)
                missing_segments = [
                    segment for segment in missing_segments if str(segment["id"]) not in batch_result
                ]
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "translation repair request failed for %s items; falling back to per-item retry: %s",
                    len(missing_segments),
                    exc,
                )

        for segment in missing_segments:
            try:
                single_result = _request_translation_map([segment])
                batch_result.update(single_result)
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "single-segment translation retry failed for %s: %s",
                    segment.get("id"),
                    exc,
                )

        missing = [str(segment["id"]) for segment in batch_segments if str(segment["id"]) not in batch_result]
        if missing:
            logging.getLogger(__name__).warning("translation still missing item ids: %s", ", ".join(missing))
            raise DocOpRouteError("AI 未返回完整译文，请重试。")
        return batch_result

    max_workers = min(_TRANSLATE_MAX_WORKERS, len(batches))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_translate_batch, batch) for batch in batches]
        for future in concurrent.futures.as_completed(futures):
            translated.update(future.result())
    return translated


def _build_translation_batches(segments: List[Dict[str, object]]) -> List[List[Dict[str, object]]]:
    batches: List[List[Dict[str, object]]] = []
    current: List[Dict[str, object]] = []
    current_chars = 0

    for segment in segments:
        text = str(segment.get("text", "") or "")
        candidate_chars = current_chars + len(text)
        if current and (
            candidate_chars > _TRANSLATE_BATCH_INPUT_CHARS or len(current) >= _TRANSLATE_BATCH_MAX_SEGMENTS
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(segment)
        current_chars += len(text)

    if current:
        batches.append(current)
    return batches


def _extract_translation_table_rows(block: BlockRecord) -> List[str]:
    if block.tag != "table":
        return []
    rows: List[str] = []
    for row in block.element.xpath(".//tr"):
        cells = [
            _normalize_space(cell.text_content())
            for cell in row.xpath("./th|./td")
            if _normalize_space(cell.text_content())
        ]
        if cells:
            rows.append(" | ".join(cells))
    return rows


def _to_translation_blocks(blocks: List[BlockRecord]) -> List[TranslationBlock]:
    return [
        TranslationBlock(
            index=block.index,
            tag=block.tag,
            text=block.text,
            table_rows=_extract_translation_table_rows(block),
        )
        for block in blocks
    ]


def _build_translate_result_panel(
    instruction: str,
    selection_text: str,
    blocks: List[BlockRecord],
    target_indexes: List[int],
    timeout_seconds: float,
    max_retries: int,
    session_factory=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> tuple[str, str]:
    try:
        result = translate_blocks_to_panel_service(
            instruction=instruction,
            selection_text=selection_text,
            blocks=_to_translation_blocks(blocks),
            target_indexes=target_indexes,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            session_factory=session_factory,
            progress_callback=progress_callback,
        )
    except ValueError as exc:
        raise DocOpRouteError(str(exc)) from exc
    return result.title, result.html


def _build_translation_segments(blocks: List[BlockRecord], target_indexes: List[int]) -> List[Dict[str, object]]:
    return build_translation_segments_service(_to_translation_blocks(blocks), target_indexes)


def _translate_segments_in_batches(
    instruction: str,
    selection_text: str,
    segments: List[Dict[str, object]],
    timeout_seconds: float,
    max_retries: int,
    session_factory=None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, str]:
    return translate_segments_in_batches_service(
        instruction=instruction,
        selection_text=selection_text,
        segments=segments,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
        session_factory=session_factory,
        progress_callback=progress_callback,
    )


def _build_translation_batches(segments: List[Dict[str, object]]) -> List[List[Dict[str, object]]]:
    return build_translation_batches_service(segments)


def _build_extract_result_panel(
    instruction: str,
    blocks: List[BlockRecord],
    target_indexes: List[int],
) -> tuple[str, str]:
    normalized_instruction = _normalize_instruction(instruction)
    prefer_money = any(token in normalized_instruction for token in _AMOUNT_HINT_TOKENS if token != "数字")
    hits = _extract_numeric_hits(blocks, target_indexes, money_only=prefer_money)
    if prefer_money and not hits:
        hits = _extract_numeric_hits(blocks, target_indexes, money_only=False)

    title = "金额提取结果" if prefer_money else "数值提取结果"
    if not hits:
        summary = (
            '<div class="doc-generated-summary">'
            "未识别到明确的金额或数值表达，原文未改动。"
            "</div>"
        )
        return title, summary

    summary = (
        '<div class="doc-generated-summary">'
        f"共提取 {len(hits)} 项结果，内容展示在独立窗口中，原文未改动。"
        "</div>"
    )
    items_html = []
    for hit in hits:
        items_html.append(
            '<section class="doc-generated-item">'
            '<div class="doc-generated-item-head">'
            f"<strong>{html_module.escape(str(hit['value']))}</strong>"
            f"<span>第 {int(hit['block_index']) + 1} 段</span>"
            "</div>"
            f"<p>{_highlight_extract_match(str(hit['snippet']), str(hit['value']))}</p>"
            "</section>"
        )
    return title, summary + f'<div class="doc-generated-list">{"".join(items_html)}</div>'


def _extract_numeric_hits(
    blocks: List[BlockRecord],
    target_indexes: List[int],
    money_only: bool,
) -> List[Dict[str, object]]:
    pattern = _MONEY_EXPRESSION_PATTERN if money_only else _NUMBER_EXPRESSION_PATTERN
    hits: List[Dict[str, object]] = []
    seen = set()

    for index in target_indexes:
        if not (0 <= index < len(blocks)):
            continue
        text = _normalize_space(blocks[index].text)
        if not text:
            continue
        snippets = _extract_numeric_scan_snippets(blocks[index], money_only=money_only)
        if not snippets:
            snippets = [text]
        for snippet in snippets:
            normalized_snippet = _normalize_space(snippet)
            for match in pattern.finditer(normalized_snippet):
                value = _normalize_space(match.group(0))
                if not value:
                    continue
                excerpt = _trim_extract_snippet(normalized_snippet, match.start(), match.end())
                dedupe_key = (value, excerpt)
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                hits.append({"value": value, "snippet": excerpt, "block_index": index})
                if len(hits) >= 60:
                    return hits
    return hits


def _extract_numeric_scan_snippets(block: BlockRecord, money_only: bool) -> List[str]:
    if block.tag == "table":
        rows = []
        for row in block.element.xpath(".//tr"):
            cells = [
                _normalize_space(cell.text_content())
                for cell in row.xpath("./th|./td")
                if _normalize_space(cell.text_content())
            ]
            if cells:
                rows.append(" | ".join(cells))
        if rows:
            return rows
    split_pattern = r"(?<=[。！？；;!?])\s*|\n+"
    if money_only:
        split_pattern = r"(?<=[。！？；;!?])\s*|[，,]\s*|\n+"
    return [piece for piece in re.split(split_pattern, block.text) if piece and piece.strip()]


def _trim_extract_snippet(text: str, start: int, end: int, radius: int = 56) -> str:
    snippet_start = max(0, start - radius)
    snippet_end = min(len(text), end + radius)
    snippet = text[snippet_start:snippet_end].strip()
    if snippet_start > 0:
        snippet = f"...{snippet}"
    if snippet_end < len(text):
        snippet = f"{snippet}..."
    return _normalize_space(snippet)


def _highlight_extract_match(text: str, value: str) -> str:
    index = text.find(value)
    if index < 0:
        return html_module.escape(text)
    prefix = html_module.escape(text[:index])
    matched = html_module.escape(value)
    suffix = html_module.escape(text[index + len(value):])
    return f"{prefix}<mark>{matched}</mark>{suffix}"


# ---------------------------------------------------------------------------
# Quill-compatible inline formatting helpers
# ---------------------------------------------------------------------------
# Quill uses Delta internally: it only preserves <strong>/<em>/<u> semantic
# tags and inline <span style="..."> for color/font-size/font-family.
# Block-level CSS like text-align is fine on block elements.

_SEMANTIC_TAG_MAP = {
    "bold": "strong",
    "italic": "em",
    "underline": "u",
}

_BLOCK_STYLE_KEYS = {"text-align"}


def _wrap_block_text_with_tag(element, tag_name: str) -> bool:
    """Wrap all direct text inside *element* with a semantic tag."""
    changed = False
    if getattr(element, "text", None) and element.text.strip():
        wrapper = etree.Element(tag_name)
        wrapper.text = element.text
        element.text = None
        element.insert(0, wrapper)
        changed = True

    for child in list(element):
        if _tag_name(child) == tag_name:
            continue
        if _wrap_block_text_with_tag(child, tag_name):
            changed = True
        if child.tail and child.tail.strip():
            wrapper = etree.Element(tag_name)
            wrapper.text = child.tail
            child.tail = None
            parent = child.getparent()
            if parent is not None:
                parent.insert(list(parent).index(child) + 1, wrapper)
            changed = True
    return changed


def _wrap_block_text_with_style(element, inline_style: str) -> bool:
    """Wrap all direct text inside *element* with ``<span style="...">``."""
    changed = False
    if getattr(element, "text", None) and element.text.strip():
        span = etree.Element("span")
        span.set("style", inline_style)
        span.text = element.text
        element.text = None
        element.insert(0, span)
        changed = True

    for child in list(element):
        if _tag_name(child) == "span" and inline_style in (child.get("style") or ""):
            continue
        if _wrap_block_text_with_style(child, inline_style):
            changed = True
        if child.tail and child.tail.strip():
            span = etree.Element("span")
            span.set("style", inline_style)
            span.text = child.tail
            child.tail = None
            parent = child.getparent()
            if parent is not None:
                parent.insert(list(parent).index(child) + 1, span)
            changed = True
    return changed


def _apply_local_format(html_content: str, selection_text: str, plan: DocOpPlan) -> tuple[str, int]:
    root = _parse_html_root(html_content)
    blocks = _collect_block_records(root)
    target_indexes = _select_target_blocks(blocks, plan.scope, selection_text)
    if not target_indexes and blocks:
        target_indexes = [blocks[0].index]

    changed_blocks = 0
    if "trim_whitespace" in plan.actions:
        changed_blocks += _trim_image_whitespace(blocks)

    # Entity highlighting: LLM extracts entity list → regex inline coloring
    if plan.scope == "entity_highlight" and plan.style.get("color"):
        entity_type = plan.style.get("entity_type", "实体")
        color_value = plan.style["color"]
        full_text = "\n".join(block.text for block in blocks if block.text.strip())
        entities = _extract_entities_via_llm(full_text, entity_type)
        if entities:
            for block in blocks:
                if _highlight_entities(block.element, entities, color_value):
                    changed_blocks += 1
        if not changed_blocks:
            raise DocOpRouteError(f"未在文档中识别到{entity_type}，请确认文档内容包含相关实体。")
        return _serialize_html_fragment(root), changed_blocks

    for index in target_indexes:
        if not (0 <= index < len(blocks)):
            continue
        block = blocks[index]
        block_changed = False
        if plan.scope == "numbers" and plan.style.get("number-color"):
            if _highlight_numbers(block.element, plan.style["number-color"]):
                changed_blocks += 1
            continue
        for target in _iter_style_targets(block.element, plan.scope):
            # Block-level styles (text-align) stay on the block element
            block_css = {k: v for k, v in plan.style.items()
                         if k in _BLOCK_STYLE_KEYS and v}
            if block_css:
                before = target.get("style", "")
                _merge_element_style(target, block_css)
                block_changed = block_changed or before != target.get("style", "")

            # Semantic tags: bold → <strong>, italic → <em>, underline → <u>
            for action_key, sem_tag in _SEMANTIC_TAG_MAP.items():
                if action_key in plan.actions:
                    if _wrap_block_text_with_tag(target, sem_tag):
                        block_changed = True

            # Inline span styles: color, font-size, font-family
            inline_parts = []
            for css_key in ("color", "font-size", "font-family"):
                css_val = plan.style.get(css_key, "")
                if css_val:
                    inline_parts.append(f"{css_key}:{css_val}")
            if inline_parts:
                if _wrap_block_text_with_style(target, ";".join(inline_parts)):
                    block_changed = True

        if block_changed:
            changed_blocks += 1

    if not changed_blocks:
        raise DocOpRouteError("当前指令未匹配到可执行的本地格式化目标，请换个更具体的描述。")
    return _serialize_html_fragment(root), changed_blocks


def _apply_llm_patch(
    instruction: str,
    html_content: str,
    selection_text: str,
    plan: DocOpPlan,
    timeout_seconds: float,
    max_retries: int,
) -> tuple[str, int]:
    root = _parse_html_root(html_content)
    blocks = _collect_block_records(root)
    target_indexes = _select_target_blocks(blocks, plan.scope, selection_text)
    if not target_indexes:
        # delete 且指定了具体 scope 但无匹配目标 → 直接返回原始 HTML
        if plan.semantic_action == "delete" and plan.scope not in {"whole_document", ""}:
            return html_content, 0
        target_indexes = [record.index for record in blocks]

    # delete 操作：直接删除目标块（不需要 LLM 生成替换内容）
    if plan.semantic_action == "delete":
        changed_blocks = 0
        for index in reversed(target_indexes):
            if 0 <= index < len(blocks):
                element = blocks[index].element
                parent = element.getparent()
                if parent is not None:
                    parent.remove(element)
                    changed_blocks += 1
        if not changed_blocks:
            raise DocOpRouteError("未找到可删除的目标内容。")
        return _serialize_html_fragment(root), changed_blocks

    if plan.semantic_action in {"summary", "extract"}:
        changed = _append_llm_generated_blocks(
            root=root,
            instruction=instruction,
            selection_text=selection_text,
            blocks=blocks,
            target_indexes=target_indexes,
            semantic_action=plan.semantic_action or "summary",
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
        return _serialize_html_fragment(root), changed

    batches = _build_patch_batches(blocks, target_indexes, _PATCH_BATCH_INPUT_TOKENS)
    changed_blocks = 0
    for batch_indexes in batches:
        payload = [_block_payload(blocks[index]) for index in batch_indexes]
        patch = llm_service.patch_doc_operation_blocks(
            instruction=instruction,
            blocks=payload,
            selection_text=selection_text,
            mode="replace",
            semantic_action=plan.semantic_action,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
        changed_blocks += _apply_patch_replacements(blocks, patch)
        blocks = _collect_block_records(root)

    if not changed_blocks:
        raise DocOpRouteError(PATCH_FAILURE_HINT)
    return _serialize_html_fragment(root), changed_blocks


def _apply_full_rewrite(
    instruction: str,
    html_content: str,
    selection_text: str,
    timeout_seconds: float,
    max_retries: int,
) -> tuple[str, int]:
    prompt = build_doc_op_prompt(instruction=instruction, html_content=html_content, selection_text=selection_text)
    max_output_tokens = resolve_doc_op_budget(html_content=html_content, prompt_text=prompt)
    messages = [
        {
            "role": "system",
            "content": (
                "You are a professional HTML document editor.\n"
                "Given an instruction and current HTML, return ONLY the updated complete HTML.\n"
                "Do not explain anything, do not include markdown code fences.\n"
                "Preserve any __DOC_ASSET_N__ placeholder values and attachment metadata exactly unless the user explicitly asks to remove them."
            ),
        },
        {"role": "user", "content": prompt},
    ]
    html = llm_service.chat_messages(
        messages=messages,
        max_tokens=max_output_tokens,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )
    return _strip_md_fence(html), 1


def _append_llm_generated_blocks(
    root,
    instruction: str,
    selection_text: str,
    blocks: List[BlockRecord],
    target_indexes: List[int],
    semantic_action: str,
    timeout_seconds: float,
    max_retries: int,
) -> int:
    target_blocks = [blocks[index] for index in target_indexes if 0 <= index < len(blocks)]
    context_indexes = _expand_indexes_with_context(blocks, target_indexes, before=2, after=0)
    context_blocks = [blocks[index] for index in context_indexes if 0 <= index < len(blocks)]
    payload = [_block_payload(block) for block in context_blocks]
    patch = llm_service.patch_doc_operation_blocks(
        instruction=instruction,
        blocks=payload,
        selection_text=selection_text,
        mode="append_after",
        semantic_action=semantic_action,
        timeout_seconds=timeout_seconds,
        max_retries=max_retries,
    )
    appended_blocks = patch.get("blocks", []) if isinstance(patch, dict) else []
    if not isinstance(appended_blocks, list) or not appended_blocks:
        raise DocOpRouteError(PATCH_FAILURE_HINT)

    after_index = patch.get("after_index") if isinstance(patch, dict) else None
    if not isinstance(after_index, int):
        after_index = target_blocks[-1].index if target_blocks else len(blocks) - 1

    anchor = blocks[after_index].element if 0 <= after_index < len(blocks) else None
    if anchor is None:
        raise DocOpRouteError(PATCH_FAILURE_HINT)

    parent = anchor.getparent()
    if parent is None:
        raise DocOpRouteError(PATCH_FAILURE_HINT)

    insert_pos = parent.index(anchor) + 1
    changed = 0
    for block_html in appended_blocks:
        for node in _fragment_to_nodes(str(block_html or "")):
            parent.insert(insert_pos, node)
            insert_pos += 1
            changed += 1
    if not changed:
        raise DocOpRouteError(PATCH_FAILURE_HINT)
    return changed


def _build_patch_batches(blocks: List[BlockRecord], target_indexes: List[int], max_tokens: int) -> List[List[int]]:
    batches: List[List[int]] = []
    current: List[int] = []
    current_tokens = 0
    for index in target_indexes:
        block = blocks[index]
        block_tokens = estimate_token_count(block.html) + estimate_token_count(block.text)
        if current and current_tokens + block_tokens > max_tokens:
            batches.append(current)
            current = []
            current_tokens = 0
        current.append(index)
        current_tokens += block_tokens
    if current:
        batches.append(current)
    return batches or [target_indexes]


def _apply_patch_replacements(blocks: List[BlockRecord], patch: Dict[str, object]) -> int:
    if not isinstance(patch, dict):
        return 0
    replacements = patch.get("blocks", [])
    if not isinstance(replacements, list):
        return 0
    changed = 0
    for item in replacements:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        html_value = str(item.get("html", "") or "").strip()
        if not isinstance(index, int) or not html_value or not (0 <= index < len(blocks)):
            continue
        old_element = blocks[index].element
        new_nodes = _fragment_to_nodes(html_value)
        if not new_nodes:
            continue
        parent = old_element.getparent()
        if parent is None:
            continue
        insert_pos = parent.index(old_element)
        for offset, new_node in enumerate(new_nodes):
            parent.insert(insert_pos + offset, new_node)
        parent.remove(old_element)
        changed += 1
    return changed


def _select_target_blocks(blocks: List[BlockRecord], scope: str, selection_text: str) -> List[int]:
    if not blocks:
        return []
    if scope == "heading":
        indexes = [block.index for block in blocks if block.tag in _HEADING_TAGS]
        if indexes:
            return indexes
        # Fallback: find the first short, non-empty paragraph (likely the title)
        for block in blocks:
            text = block.text.strip()
            if text and len(text) < 80 and block.tag == "p":
                return [block.index]
        return [blocks[0].index]
    if scope == "first_paragraph":
        for block in blocks:
            if block.tag in {"p", "div"} and block.text:
                return [block.index]
        return [blocks[0].index]
    if scope == "selected_text" and selection_text.strip():
        indexes = [block.index for block in blocks if selection_text.strip() in block.text]
        return indexes
    if scope == "numbers":
        indexes = [block.index for block in blocks if re.search(r"\d", block.text)]
        return indexes or [block.index for block in blocks]
    if scope == "images":
        indexes = [block.index for block in blocks if block.tag == "img" or block.element.xpath(".//img")]
        return indexes
    if scope == "tables":
        indexes = [block.index for block in blocks if block.tag == "table"]
        return indexes
    if scope == "blank_paragraphs":
        indexes = [block.index for block in blocks if _is_blank_text_block(block.element)]
        return indexes
    if scope == "document_end":
        return [blocks[-1].index]
    return [block.index for block in blocks]


def _expand_indexes_with_context(blocks: List[BlockRecord], indexes: List[int], before: int = 1, after: int = 1) -> List[int]:
    if not blocks:
        return []
    expanded = set()
    for index in indexes:
        start = max(0, index - before)
        end = min(len(blocks) - 1, index + after)
        expanded.update(range(start, end + 1))
    return sorted(expanded)


def _trim_image_whitespace(blocks: List[BlockRecord]) -> int:
    changed = 0
    image_indexes = [record.index for record in blocks if record.tag == "img" or record.element.xpath(".//img")]
    for index in image_indexes:
        element = blocks[index].element
        if _strip_blank_inline_text(element):
            changed += 1
        for neighbor in (index - 1, index + 1):
            if 0 <= neighbor < len(blocks) and _is_blank_text_block(blocks[neighbor].element):
                parent = blocks[neighbor].element.getparent()
                if parent is not None:
                    parent.remove(blocks[neighbor].element)
                    changed += 1
    return changed


def _strip_blank_inline_text(element) -> bool:
    changed = False
    if element.text and element.text.strip() == "":
        if element.text:
            element.text = ""
            changed = True
    for child in element:
        if child.tail and child.tail.strip() == "":
            if child.tail:
                child.tail = ""
                changed = True
        changed = _strip_blank_inline_text(child) or changed
    return changed


# ── Entity highlighting helpers (LLM NER + local DOM coloring) ────────

_ENTITY_HL_MARKER = "data-entity-hl"


def _extract_entities_via_llm(text: str, entity_type: str) -> List[str]:
    """Use LLM to extract a list of entity strings from document text."""
    if not text.strip():
        return []

    # Truncate to avoid excessive LLM input
    truncated = text[:4000]
    prompt = (
        f"请从以下文本中提取所有的「{entity_type}」实体。\n"
        f"仅输出实体名称列表，每行一个，不要编号，不要解释。\n"
        f"如果没有找到任何{entity_type}，输出「无」。\n\n"
        f"---\n{truncated}\n---"
    )

    try:
        response = llm_service.chat_messages(
            messages=[{"role": "user", "content": prompt}],
            max_tokens=500,
            timeout_seconds=15,
        )
        raw = str(response or "").strip()
        if not raw or raw == "无":
            return []

        entities = []
        for line in raw.split("\n"):
            entity = line.strip().strip("-").strip("•").strip("·").strip("*").strip()
            # Filter out noise: too short, too long, or looks like a sentence
            if entity and 1 < len(entity) <= 30 and "。" not in entity:
                entities.append(entity)
        # Deduplicate while preserving order
        seen = set()
        unique = []
        for e in entities:
            if e not in seen:
                seen.add(e)
                unique.append(e)
        return unique
    except Exception as exc:
        logging.getLogger(__name__).warning("Entity extraction via LLM failed: %s", exc)
        return []


def _highlight_entities(element, entities: List[str], color_value: str) -> bool:
    """Wrap occurrences of entity strings with colored <span> elements.

    Mirrors the approach used by _highlight_numbers but matches entity
    strings instead of numeric patterns.
    """
    if not entities:
        return False

    # Build a regex that matches any of the entities (longest first to avoid partial matches)
    sorted_entities = sorted(entities, key=len, reverse=True)
    escaped = [re.escape(e) for e in sorted_entities]
    pattern = re.compile("|".join(escaped))

    changed = False
    text_segments = _segment_entities(getattr(element, "text", None), pattern)
    if text_segments:
        _apply_entity_segments_to_text(element, text_segments, color_value)
        changed = True
    original_children = list(element)
    for child in original_children:
        if _tag_name(child) == "span" and child.get(_ENTITY_HL_MARKER):
            continue
        changed = _highlight_entities(child, entities, color_value) or changed
        tail_segments = _segment_entities(child.tail, pattern)
        if tail_segments:
            _apply_entity_segments_to_tail(element, child, tail_segments, color_value)
            changed = True
    return changed


def _segment_entities(text: str, pattern: re.Pattern) -> List[tuple]:
    value = str(text or "")
    if not value or not pattern.search(value):
        return []

    parts: List[tuple] = []
    last = 0
    for match in pattern.finditer(value):
        if match.start() > last:
            parts.append(("text", value[last:match.start()]))
        parts.append(("entity", match.group(0)))
        last = match.end()
    if last < len(value):
        parts.append(("text", value[last:]))
    return parts


def _apply_entity_segments_to_text(element, segments: List[tuple], color_value: str) -> None:
    element.text = None
    previous = None
    for kind, value in segments:
        if kind == "text":
            if previous is None:
                element.text = (element.text or "") + value
            else:
                previous.tail = (previous.tail or "") + value
            continue
        span = etree.Element("span")
        span.set("style", f"color:{color_value}")
        span.set(_ENTITY_HL_MARKER, "1")
        span.text = value
        if previous is None:
            element.insert(0, span)
        else:
            element.insert(element.index(previous) + 1, span)
        previous = span


def _apply_entity_segments_to_tail(parent, child, segments: List[tuple], color_value: str) -> None:
    child.tail = None
    previous = child
    insert_pos = parent.index(child) + 1
    for kind, value in segments:
        if kind == "text":
            previous.tail = (previous.tail or "") + value
            continue
        span = etree.Element("span")
        span.set("style", f"color:{color_value}")
        span.set(_ENTITY_HL_MARKER, "1")
        span.text = value
        parent.insert(insert_pos, span)
        insert_pos += 1
        previous = span


def _is_blank_text_block(element) -> bool:
    if element.xpath(".//img"):
        return False
    has_attachment = "doc-attachment" in str(element.get("class", "") or "")
    return not _normalize_space(element.text_content()) and not has_attachment


_NUM_HL_MARKER = "data-num-hl"


def _highlight_numbers(element, color_value: str) -> bool:
    """Wrap numeric tokens with colored ``<span>`` elements.

    Snapshots children before processing to avoid recursing into
    newly-inserted spans (which would cause infinite recursion).
    """
    changed = False
    text_segments = _segment_numbers(getattr(element, "text", None))
    if text_segments:
        _apply_segments_to_text(element, text_segments, color_value)
        changed = True
    original_children = list(element)
    for child in original_children:
        if _tag_name(child) == "span" and child.get(_NUM_HL_MARKER):
            continue
        changed = _highlight_numbers(child, color_value) or changed
        tail_segments = _segment_numbers(child.tail)
        if tail_segments:
            _apply_segments_to_tail(element, child, tail_segments, color_value)
            changed = True
    return changed


def _segment_numbers(text: str) -> List[tuple[str, str]]:
    value = str(text or "")
    if not re.search(r"\d", value):
        return []

    parts: List[tuple[str, str]] = []
    last = 0
    for match in re.finditer(r"\d+(?:\.\d+)?", value):
        if match.start() > last:
            parts.append(("text", value[last:match.start()]))
        parts.append(("number", match.group(0)))
        last = match.end()
    if last < len(value):
        parts.append(("text", value[last:]))
    return parts


def _apply_segments_to_text(element, segments: List[tuple[str, str]], color_value: str) -> None:
    element.text = None
    previous = None
    for kind, value in segments:
        if kind == "text":
            if previous is None:
                element.text = (element.text or "") + value
            else:
                previous.tail = (previous.tail or "") + value
            continue
        span = etree.Element("span")
        span.set("style", f"color:{color_value}")
        span.set(_NUM_HL_MARKER, "1")
        span.text = value
        if previous is None:
            element.insert(0, span)
        else:
            element.insert(element.index(previous) + 1, span)
        previous = span


def _apply_segments_to_tail(parent, child, segments: List[tuple[str, str]], color_value: str) -> None:
    child.tail = None
    previous = child
    insert_pos = parent.index(child) + 1
    for kind, value in segments:
        if kind == "text":
            previous.tail = (previous.tail or "") + value
            continue
        span = etree.Element("span")
        span.set("style", f"color:{color_value}")
        span.set(_NUM_HL_MARKER, "1")
        span.text = value
        parent.insert(insert_pos, span)
        previous = span
        insert_pos += 1


def _merge_element_style(element, new_styles: Dict[str, str]) -> None:
    current = _parse_style_attr(element.get("style", ""))
    current.update({key: value for key, value in new_styles.items() if value})
    style_text = ";".join(f"{key}:{value}" for key, value in current.items() if value)
    if style_text:
        element.set("style", style_text)
    elif element.get("style") is not None:
        del element.attrib["style"]


def _parse_style_attr(style_value: str) -> Dict[str, str]:
    styles: Dict[str, str] = {}
    for item in str(style_value or "").split(";"):
        if ":" not in item:
            continue
        key, value = item.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key:
            styles[key] = value
    return styles


def _parse_html_root(html_content: str):
    content = str(html_content or "").strip()
    if not content:
        return lxml_html.fragment_fromstring("<div></div>", create_parent=False)
    return lxml_html.fragment_fromstring(content, create_parent="div")


def _collect_block_records(root) -> List[BlockRecord]:
    if getattr(root, "text", None) and _normalize_space(root.text):
        paragraph = etree.Element("p")
        paragraph.text = root.text
        root.text = None
        root.insert(0, paragraph)

    records: List[BlockRecord] = []
    for child in list(root):
        tag = _tag_name(child)
        if tag not in _BLOCK_TAGS:
            wrapper = etree.Element("p")
            wrapper.tail = child.tail
            child.tail = None
            root.replace(child, wrapper)
            wrapper.append(child)
            child = wrapper
            tag = "p"
        records.append(
            BlockRecord(
                index=len(records),
                element=child,
                tag=tag,
                text=_normalize_space(child.text_content()),
                html=lxml_html.tostring(child, encoding="unicode", with_tail=False),
            )
        )
    return records


def _block_payload(block: BlockRecord) -> Dict[str, str]:
    return {
        "index": block.index,
        "tag": block.tag,
        "text": block.text[:1000],
        "html": block.html,
    }


def _serialize_html_fragment(root) -> str:
    parts: List[str] = []
    if getattr(root, "text", None):
        parts.append(root.text)
    for child in root:
        parts.append(lxml_html.tostring(child, encoding="unicode", with_tail=False))
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _fragment_to_nodes(fragment_html: str) -> List[object]:
    html_value = str(fragment_html or "").strip()
    if not html_value:
        return []
    wrapper = lxml_html.fragment_fromstring(html_value, create_parent="div")
    nodes = [child for child in wrapper]
    if getattr(wrapper, "text", None) and _normalize_space(wrapper.text):
        paragraph = etree.Element("p")
        paragraph.text = wrapper.text
        nodes.insert(0, paragraph)
    return nodes


def _normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _tag_name(node) -> str:
    tag = getattr(node, "tag", "")
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        tag = tag.rsplit("}", 1)[-1]
    return tag.lower()


def _iter_style_targets(element, scope: str):
    if scope == "tables" and _tag_name(element) == "table":
        descendants = [node for node in element.iterdescendants() if _tag_name(node) in {"tr", "th", "td", "p"}]
        return [element] + descendants
    return [element]


def _dedupe_preserve_order(values: List[str]) -> List[str]:
    seen = set()
    result = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _strip_md_fence(text: str) -> str:
    cleaned = str(text or "").strip()
    if cleaned.startswith("```html"):
        cleaned = cleaned[7:]
    if cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    return cleaned.strip()
