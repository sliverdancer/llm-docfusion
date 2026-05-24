"""
信息提取服务 - 混合模式(正则优先 + LLM兜底)
"""
import re
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from database import Document, ExtractedData, OperationLog
from parsers import get_parser
from config import MAX_CHUNK_SIZE
from services.fill_target_service import (
    build_field_alias_candidates as shared_build_field_alias_candidates,
    infer_field_value_kind as shared_infer_field_value_kind,
    normalize_field_key as shared_normalize_field_key,
)
from services.ocr_metrics_service import record_ocr_strategy_metric

logger = logging.getLogger(__name__)

_LLM_SEMANTIC_TIMEOUT_SECONDS = 20.0  # Reduced: Qwen3.5-Flash direct, no DeepSeek fallback overhead
_LLM_SEMANTIC_MAX_TEXT_CHARS = 12000
_LLM_TEMPLATE_TIMEOUT_SECONDS = 8.0
_LLM_TXT_TEMPLATE_TIMEOUT_SECONDS = 12.0  # Reduced from 18s: Qwen3.5-Flash typically responds in 3-8s
_LLM_TXT_DOC_CLASSIFY_TIMEOUT_SECONDS = 5.0


def _smart_sample_text(text: str, max_chars: int) -> str:
    """Sample text for LLM input, preserving head/tail/middle paragraphs.

    Instead of hard-truncating at max_chars (which loses the entire second
    half of long documents), this function distribute the budget as:
      - Head 40%: opening sections with summaries and key metrics
      - Middle 40%: evenly-spaced paragraphs from the body
      - Tail 20%: closing sections and conclusions

    This is the industry-standard "Map-Reduce" / "Needle-in-Haystack"
    approach for long-context LLM extraction (cf. LangChain, LlamaIndex).
    """
    if len(text) <= max_chars:
        return text

    head_budget = max_chars * 2 // 5   # 40%
    tail_budget = max_chars // 5       # 20%
    middle_budget = max_chars - head_budget - tail_budget  # 40%

    head = text[:head_budget]
    tail = text[-tail_budget:]

    # Sample middle paragraphs evenly
    middle_text = text[head_budget:len(text) - tail_budget]
    paragraphs = [p.strip() for p in re.split(r'\n\s*\n|\n', middle_text) if p.strip()]

    if not paragraphs:
        return head + "\n...\n" + tail

    # Select paragraphs evenly distributed across the middle section
    sampled: list[str] = []
    budget_remaining = middle_budget
    step = max(1, len(paragraphs) // max(1, middle_budget // 200))
    for i in range(0, len(paragraphs), step):
        para = paragraphs[i]
        if len(para) > budget_remaining:
            break
        sampled.append(para)
        budget_remaining -= len(para) + 1  # +1 for newline
        if budget_remaining <= 0:
            break

    return head + "\n" + "\n".join(sampled) + "\n" + tail


# 全局提取进度跟踪
extraction_progress: Dict[int, Dict] = {}

# ==================== 正则提取引擎 ====================

# 通用键值对模式: "字段名：值" 或 "字段名: 值"
KV_PATTERN = re.compile(
    r'(?:^|[\s，,;；\|│\t])'
    r'([\u4e00-\u9fff\w]{1,15})'    # 字段名（1-15个中文/英文字符）
    r'[：:\s]*[是为]?\s*'
    r'([^\n，,；;：:\|│\t]{1,100})',   # 字段值（最多100个字符）
    re.MULTILINE
)

# 常见字段名映射（用于分类）
FIELD_CATEGORIES = {
    "人物": ["姓名", "名字", "性别", "年龄", "身份证", "手机", "电话", "联系方式",
            "出生", "生日", "民族", "籍贯", "学历", "职业", "职务", "工作单位",
            "婚姻", "政治面貌", "身高", "体重", "血型"],
    "地址": ["地址", "住址", "居住地", "户籍", "省", "市", "区", "县", "街道",
            "小区", "门牌", "邮编", "邮政编码"],
    "组织": ["单位", "公司", "企业", "机构", "部门", "学校", "医院"],
    "时间": ["日期", "时间", "年份", "月份", "期限"],
    "数值": ["金额", "价格", "费用", "工资", "收入", "面积", "数量"],
}

def _categorize_field(field_name: str) -> str:
    """根据字段名判断分类"""
    for category, keywords in FIELD_CATEGORIES.items():
        for kw in keywords:
            if kw in field_name:
                return category
    return "其他"

# Generalized indicator name suffixes — these noun-endings are the hallmark of
# statistical fields across all Chinese-language domains (finance, demographics,
# environment, public health, industry, etc.).
_INDICATOR_NOUN_SUFFIXES = (
    "数", "人", "额", "率", "量", "值", "费", "金", "次", "家", "个",
    "亿", "万", "户", "件", "吨", "亩", "积", "口", "位", "台",
    "辆", "套", "条", "间", "张", "例", "份", "项", "部", "所",
    "处", "座", "层", "支", "种", "类",
)
# Short phrases that are trend descriptions, not independent indicators
_TREND_PHRASE_PATTERNS = re.compile(
    r"^(?:比上年|同比|较上年|比去年|较去年|环比)?"
    r"(?:增长|增加|下降|减少|回落|提高|上升|降低|收窄|扩大|持平|不变)"
    r".*$"
)
_NON_INDICATOR_WORDS = {
    "其中", "比上年", "同比", "按", "其", "全", "共", "约", "达",
    "较", "为", "有", "和", "与", "及", "在", "从", "到", "比",
    "平均", "用于", "该", "本", "此",
}


def _is_valid_indicator_name(name: str) -> bool:
    """Use linguistic features rather than hardcoded keywords to determine
    whether *name* looks like a valid statistical indicator.

    Short names (< 2 chars) or pure trend phrases are rejected.
    Names with indicator-like noun suffixes pass immediately.
    Longer names (≥ 5 chars) pass even without a suffix match, as they are
    more likely to be legitimate compound indicators.
    """
    s = name.strip()
    if len(s) < 2:
        return False
    if s in _NON_INDICATOR_WORDS:
        return False
    if _TREND_PHRASE_PATTERNS.fullmatch(s):
        return False
    # Names ending with a quantifier/noun suffix are almost certainly indicators
    if any(s.endswith(suf) for suf in _INDICATOR_NOUN_SUFFIXES):
        return True
    # Longer compound phrases are likely valid even without a suffix match
    return len(s) >= 5


def _extract_by_regex(text: str) -> List[Dict]:
    """使用正则表达式从文本中提取键值对信息"""
    results = []
    seen = set()

    # 方法1: 显式键值对 "字段名：值"
    kv_regex = re.compile(
        r'([\u4e00-\u9fff\w/（）\(\)]{1,20})\s*[：:]\s*(.+?)(?=[;\n\r]|[\u4e00-\u9fff\w/（）\(\)]{1,20}\s*[：:]|$)',
        re.MULTILINE
    )
    for m in kv_regex.finditer(text):
        field_name = m.group(1).strip()
        field_value = m.group(2).strip().rstrip('，,；;。.')
        if not field_value or len(field_value) > 200 or len(field_name) > 20:
            continue
        if field_name in ('http', 'https', 'ftp', 'www'):
            continue
        key = (field_name, field_value)
        if key not in seen:
            seen.add(key)
            results.append({
                "category": _categorize_field(field_name),
                "field_name": field_name,
                "field_value": field_value,
                "source_text": m.group(0).strip()[:200],
                "confidence": 0.9
            })

    # 方法2: 表格行模式 (用 | 或制表符分隔的数据)
    table_regex = re.compile(r'^[|\t](.+?)[|\t](.+?)(?:[|\t](.+?))*$', re.MULTILINE)
    for m in table_regex.finditer(text):
        cells = [c.strip() for c in re.split(r'[|\t]+', m.group(0)) if c.strip()]
        if len(cells) >= 2:
            for i in range(0, len(cells) - 1, 2):
                fn = cells[i]
                fv = cells[i + 1] if i + 1 < len(cells) else ""
                if fn and fv and len(fn) <= 20:
                    key = (fn, fv)
                    if key not in seen:
                        seen.add(key)
                        results.append({
                            "category": _categorize_field(fn),
                            "field_name": fn,
                            "field_value": fv,
                            "source_text": m.group(0).strip()[:200],
                            "confidence": 0.85
                        })

    # 方法3: 中文叙述型统计数据提取
    # 匹配 "指标名称 + 数值 + 单位" 模式，如：
    #   "全年生产总值（GDP）13507.69亿元"
    #   "第一产业增加值343.26亿元，增长3.0%"
    #   "年末常住人口985.3万人"
    _CN_STAT_PATTERN = re.compile(
        r'([\u4e00-\u9fff][\u4e00-\u9fff（）\(\)A-Za-z0-9\.·\u4e00-\u9fff]{1,24}?)'  # 指标名（必须以中文开头，2-25字）
        r'\s*'
        r'([\d,]+(?:\.\d+)?)'                            # 数值
        r'\s*'
        r'(万亿元|亿元|万元|元|万亿|亿|万人|万户|万家|万辆|万吨|万台|万套|万间|万张|万个|万亩|万平方米|万公里|万千瓦|万千瓦时|亿千瓦时|人|户|家|个|件|吨|公里|平方公里|平方米|千米|公顷|亩|%|‰)',
        re.UNICODE,
    )
    # 增长/下降模式
    _CN_CHANGE_PATTERN = re.compile(
        r'(?:比上年|同比|较上年|比去年|较去年)'
        r'(?:增长|增加|下降|减少|回落|提高|上升|降低|收窄|扩大)'
        r'\s*'
        r'([\d,]+(?:\.\d+)?)'
        r'\s*'
        r'(%|个百分点|万人|万元|亿元|万|亿)?',
        re.UNICODE,
    )

    # 对每个句子提取统计指标
    sentences = re.split(r'[。；\n]+', text)
    for sent in sentences:
        sent = sent.strip()
        if len(sent) < 6:
            continue

        # 提取所有 "指标+数值+单位" 组合
        for m in _CN_STAT_PATTERN.finditer(sent):
            indicator = m.group(1).strip().lstrip('，,、。·；的和与及有为其中较比在从到')
            value = m.group(2).replace(',', '')
            unit = m.group(3)

            # 跳过纯年份（2020、2024等）
            if re.fullmatch(r'\d{4}', value) and ('年' in sent[max(0, m.start()-2):m.end()+2]):
                continue
            # 跳过太短或不像指标名称的片段
            if not _is_valid_indicator_name(indicator):
                continue

            field_name = indicator
            field_value = f"{value}{unit}"

            key = (field_name, field_value)
            if key not in seen:
                seen.add(key)

                # 在同句中查找增长率
                change_match = _CN_CHANGE_PATTERN.search(sent[m.end():m.end() + 60])
                source = sent[:200]
                change_info = ""
                if change_match:
                    change_val = change_match.group(1)
                    change_unit = change_match.group(2) or "%"
                    change_verb = re.search(r'(增长|增加|下降|减少|回落|提高|上升|降低)', sent[m.end():m.end() + 30])
                    verb = change_verb.group(1) if change_verb else "变化"
                    change_info = f"，{verb}{change_val}{change_unit}"

                results.append({
                    "category": _categorize_field(field_name),
                    "field_name": field_name,
                    "field_value": field_value + change_info,
                    "source_text": source,
                    "confidence": 0.88
                })

    return results


def _extract_entities_by_pattern(text: str) -> List[Dict]:
    """使用特定模式提取常见实体"""
    results = []
    seen = set()

    patterns = [
        # 手机号
        (r'(?:手机|电话|联系方式|tel|phone)[：:\s]*(\d{11})', "人物", "手机号"),
        (r'(?<!\d)(1[3-9]\d{9})(?!\d)', "人物", "手机号"),
        # 身份证
        (r'(?:身份证|证件)[号码：:\s]*(\d{17}[\dXx])', "人物", "身份证号"),
        (r'(?<!\d)(\d{17}[\dXx])(?!\d)', "人物", "身份证号"),
        # 邮箱
        (r'(?:邮箱|email|e-mail)[：:\s]*([\w.+-]+@[\w-]+\.[\w.-]+)', "联系方式", "邮箱"),
        (r'([\w.+-]+@[\w-]+\.[\w.-]+)', "联系方式", "邮箱"),
        # 日期
        (r'(\d{4}[-年/]\d{1,2}[-月/]\d{1,2}[日]?)', "时间", "日期"),
        # 金额
        (r'(?:金额|费用|价格|工资|收入)[：:\s]*([\d,.]+)\s*(?:元|万|千)?', "数值", "金额"),
    ]

    for pattern, category, field_name in patterns:
        for m in re.finditer(pattern, text, re.IGNORECASE):
            value = m.group(1).strip()
            key = (field_name, value)
            if key not in seen:
                seen.add(key)
                results.append({
                    "category": category,
                    "field_name": field_name,
                    "field_value": value,
                    "source_text": m.group(0).strip()[:200],
                    "confidence": 0.95
                })

    return results


_IMAGE_FILE_TYPES = {"png", "jpg", "jpeg", "bmp", "tiff", "tif", "webp"}
_CITY_GROUP_HEADERS = ["一线城市", "准一线城市", "二线城市", "三线城市", "四线城市", "五线城市"]
_TEXT_FRIENDLY_FILE_TYPES = {"txt", "md"}
_SPREADSHEET_FILE_TYPES = {"xlsx", "xls"}
_REGION_FIELD_HEADERS = ["地区", "人口", "人均GDP", "每日检测数", "病例数"]
_CITY_ECONOMY_FIELD_HEADERS = ["城市名", "GDP总量（亿元）", "常住人口（万）", "人均GDP（元）", "一般公共预算收入（亿元）"]


_TXT_DOC_TYPE_UNKNOWN = "unknown"
_TXT_DOC_TYPE_STAT_BULLETIN = "statistical_bulletin"
_TXT_DOC_TYPE_INDUSTRY_REPORT = "industry_report"
_TXT_DOC_TYPE_CITY_RANKING = "city_ranking"
_TXT_DOC_TYPE_AIR_OR_EPIDEMIC = "air_quality_or_epidemic"


def _score_image_table(table: Dict[str, Any]) -> float:
    headers = [str(h or "").strip() for h in table.get("headers", [])]
    rows = [[str(c or "").strip() for c in row] for row in (table.get("rows", []) or [])]
    if not headers or not rows:
        return 0.0

    source = str(table.get("source", "") or "")
    score = 0.0
    if source.startswith("chart_ocr"):
        score += 5.0
    elif source.startswith("grouped_ocr"):
        score += 5.0
    elif source == "grid_ocr":
        score -= 1.5

    non_empty_headers = sum(1 for h in headers if h)
    max_header_len = max((len(h) for h in headers if h), default=0)
    flat_cells = [cell for row in rows[:6] for cell in row if cell]
    fill_ratio = len(flat_cells) / max(sum(len(row) for row in rows[:6]), 1)

    score += min(non_empty_headers, 8) * 0.35
    score += min(len(rows), 20) * 0.08
    score += fill_ratio * 1.4

    if max_header_len > 18:
        score -= 0.8
    if headers and len(headers) >= 4 and sum(1 for h in headers if "GYBRAND" in h.upper()) >= 2:
        score -= 4.0
    if any("GYBRAND" in cell.upper() for cell in flat_cells):
        score -= 2.0

    return score


def _build_grouped_table_from_ocr_items(ocr_items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not ocr_items:
        return None

    try:
        from services.table_fill_service import _extract_grouped_city_rows_from_ocr_items
    except Exception:
        return None

    for size in range(len(_CITY_GROUP_HEADERS), 1, -1):
        headers = _CITY_GROUP_HEADERS[:size]
        rows = _extract_grouped_city_rows_from_ocr_items(ocr_items, headers)
        if not rows:
            continue

        matrix_rows: List[List[str]] = []
        for row in rows:
            cells = row.get("cells", {}) or {}
            matrix_rows.append([str(cells.get(str(i), "") or "") for i in range(len(headers))])

        non_empty = sum(1 for row in matrix_rows for cell in row if str(cell).strip())
        if non_empty < len(headers) * 2:
            continue

        return {
            "headers": headers,
            "rows": matrix_rows,
            "source": "grouped_ocr_spatial",
        }

    return None


def _pick_structured_image_tables(parsed: Dict[str, Any]) -> List[Dict[str, Any]]:
    tables = list(parsed.get("tables", []) or [])
    grouped_table = _build_grouped_table_from_ocr_items(parsed.get("ocr_items", []) or [])
    if grouped_table:
        tables.append(grouped_table)

    if not tables:
        return []

    preferred = [
        table for table in tables
        if str(table.get("source", "") or "").startswith(("chart_ocr", "grouped_ocr"))
    ]
    if preferred:
        return preferred

    scored = sorted(
        ((table, _score_image_table(table)) for table in tables),
        key=lambda item: item[1],
        reverse=True,
    )
    return [table for table, score in scored if score >= 2.2]


def _table_header_category(header: str, value: str) -> str:
    category = _categorize_field(header)
    if category != "其他":
        return category

    header_text = str(header or "")
    value_text = str(value or "")
    if any(token in header_text for token in ("城市", "地区", "区域", "类别", "名称", "项目", "站点")):
        return "地址"
    if any(token in header_text for token in ("一线", "二线", "三线", "四线", "五线", "梯队")):
        return "地址"
    if re.search(r'^[+-]?\d[\d,]*(?:\.\d+)?%?$', value_text):
        return "数值"
    return "其他"


def _extract_structured_items_from_image_parse(parsed: Dict[str, Any]) -> List[Dict]:
    items: List[Dict] = []
    seen = set()

    metadata = parsed.get("metadata", {}) or {}
    base_conf = float(metadata.get("ocr_confidence", 0.88) or 0.88)
    conf = max(0.7, min(base_conf, 0.99))

    for table in _pick_structured_image_tables(parsed):
        headers = [str(h or "").strip() for h in table.get("headers", [])]
        rows = table.get("rows", []) or []
        if not headers or not rows:
            continue

        for row in rows:
            row_values = [str(c or "").strip() for c in row]
            row_text = " | ".join(v for v in row_values if v)
            for idx, header in enumerate(headers):
                if idx >= len(row_values):
                    continue
                value = row_values[idx]
                if not value:
                    continue
                key = (header, value)
                if key in seen:
                    continue
                seen.add(key)
                items.append({
                    "category": _table_header_category(header, value),
                    "field_name": header,
                    "field_value": value,
                    "source_text": row_text[:200],
                    "confidence": conf,
                })

    return items


def _count_textual_chars(text: str) -> int:
    return sum(1 for ch in str(text or "") if ch.isalnum() or ("\u4e00" <= ch <= "\u9fff"))


def _is_visual_heavy_document(parsed: Dict[str, Any], file_type: str, text_content: str) -> bool:
    normalized_type = str((parsed or {}).get("type", "") or "").lower()
    file_type = str(file_type or "").lower()
    if file_type in _IMAGE_FILE_TYPES or normalized_type == "image":
        return True

    image_count = len((parsed or {}).get("images", []) or [])
    paragraph_count = len((parsed or {}).get("paragraphs", []) or [])
    text_chars = _count_textual_chars(text_content)

    if normalized_type == "pdf":
        return image_count > 0 and text_chars < 1800
    if normalized_type in {"docx", "doc"}:
        return image_count > 0 and paragraph_count < 20 and text_chars < 2200
    return False


def _is_narrative_text_document(parsed: Dict[str, Any], file_type: str, text_content: str) -> bool:
    normalized_type = str((parsed or {}).get("type", "") or "").lower()
    file_type = str(file_type or "").lower()
    text_chars = _count_textual_chars(text_content)

    if file_type in _TEXT_FRIENDLY_FILE_TYPES:
        return text_chars >= 120

    if normalized_type in {"docx", "doc"}:
        paragraph_count = len((parsed or {}).get("paragraphs", []) or [])
        image_count = len((parsed or {}).get("images", []) or [])
        return paragraph_count >= 12 and image_count == 0 and text_chars >= 300

    if normalized_type == "pdf":
        image_count = len((parsed or {}).get("images", []) or [])
        return image_count == 0 and text_chars >= 600

    return False


def _extract_narrative_number(text: str, patterns: List[str]) -> str:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return ""


def _derive_narrative_title(parsed: Dict[str, Any], text_content: str, fallback_name: str = "") -> str:
    fallback_stem = str(fallback_name or "").strip()
    if fallback_stem:
        fallback_stem = re.sub(r"\.[A-Za-z0-9]+$", "", fallback_stem).strip()
        if 2 <= len(fallback_stem) <= 80:
            return fallback_stem

    paragraphs = parsed.get("paragraphs", []) or []
    for paragraph in paragraphs[:3]:
        text = str((paragraph or {}).get("text", "") or "").strip()
        if text:
            first_line = text.splitlines()[0].strip()
            if 2 <= len(first_line) <= 80:
                return first_line

    for line in str(text_content or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:80]

    return str(fallback_name or "").strip()


def _collect_narrative_summary(text_content: str, max_segments: int = 4) -> str:
    segments = [segment.strip() for segment in re.split(r"[\n\r]+", str(text_content or "")) if segment and segment.strip()]
    return "\n".join(segments[:max_segments])[:1800]


def _infer_template_doc_type_from_fields(target_fields: Optional[List[str]]) -> str:
    fields_joined = " ".join(_normalize_field_key(field) for field in _normalize_target_fields(target_fields))
    if not fields_joined:
        return _TXT_DOC_TYPE_UNKNOWN

    if any(token in fields_joined for token in ("pm10", "pm25", "o3", "so2", "no2", "aqi", "空气质量", "病例", "核酸", "确诊", "疫情")):
        return _TXT_DOC_TYPE_AIR_OR_EPIDEMIC
    if any(token in fields_joined for token in ("一线", "二线", "三线", "四线", "五线", "城市名", "人均gdp", "gdp总量")):
        return _TXT_DOC_TYPE_CITY_RANKING
    if any(token in fields_joined for token in ("行业", "药品", "流通", "销售", "批发", "零售", "市场")):
        return _TXT_DOC_TYPE_INDUSTRY_REPORT
    if any(token in fields_joined for token in ("地区生产总值", "一般公共预算", "社会消费品", "固定资产投资", "常住人口", "统计公报", "城镇化率")):
        return _TXT_DOC_TYPE_STAT_BULLETIN
    return _TXT_DOC_TYPE_UNKNOWN


def _classify_txt_document_type_locally(
    title: str,
    text_content: str,
    target_fields: Optional[List[str]] = None,
) -> Dict[str, Any]:
    summary = _collect_narrative_summary(text_content)
    title_lower = str(title or "").lower()
    text_for_score = f"{title}\n{summary}".lower()
    profiles = {
        _TXT_DOC_TYPE_STAT_BULLETIN: [
            "统计公报",
            "国民经济和社会发展",
            "地区生产总值",
            "社会消费品零售总额",
            "固定资产投资",
            "一般公共预算",
            "常住人口",
            "城镇化率",
            "规模以上工业",
        ],
        _TXT_DOC_TYPE_INDUSTRY_REPORT: [
            "行业运行",
            "分析报告",
            "药品流通",
            "销售总额",
            "市场规模",
            "行业",
            "批发",
            "零售",
            "企业",
            "同比",
        ],
        _TXT_DOC_TYPE_CITY_RANKING: [
            "百强",
            "榜单",
            "排名",
            "一线城市",
            "二线城市",
            "三线城市",
            "城市经济",
            "城市名",
            "top",
        ],
        _TXT_DOC_TYPE_AIR_OR_EPIDEMIC: [
            "空气质量",
            "优良天数",
            "aqi",
            "pm2.5",
            "pm10",
            "臭氧",
            "二氧化硫",
            "二氧化氮",
            "病例",
            "疫情",
            "核酸",
            "确诊",
        ],
    }

    scores: Dict[str, float] = {}
    for doc_type, keywords in profiles.items():
        score = 0.0
        for keyword in keywords:
            keyword_lower = keyword.lower()
            if keyword_lower in title_lower:
                score += 3.0
            elif keyword_lower in text_for_score:
                score += 1.0
        scores[doc_type] = score

    if re.search(r"第?\d+名|百强|榜单", text_for_score):
        scores[_TXT_DOC_TYPE_CITY_RANKING] += 2.5
    if re.search(r"pm\s*2\.?5|pm\s*10|aqi|空气质量", text_for_score):
        scores[_TXT_DOC_TYPE_AIR_OR_EPIDEMIC] += 2.5
    if re.search(r"统计公报|国民经济和社会发展", text_for_score):
        scores[_TXT_DOC_TYPE_STAT_BULLETIN] += 2.5
    if re.search(r"行业运行|分析报告|药品流通", text_for_score):
        scores[_TXT_DOC_TYPE_INDUSTRY_REPORT] += 2.5

    template_type = _infer_template_doc_type_from_fields(target_fields)
    if template_type != _TXT_DOC_TYPE_UNKNOWN:
        scores[template_type] = scores.get(template_type, 0.0) + 1.0

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    top_type, top_score = ranked[0] if ranked else (_TXT_DOC_TYPE_UNKNOWN, 0.0)
    second_score = ranked[1][1] if len(ranked) > 1 else 0.0
    confidence = 0.0
    if top_score > 0:
        confidence = min(0.98, 0.35 + min(top_score / 10.0, 0.45) + min((top_score - second_score) / 8.0, 0.18))
    if top_score <= 0:
        top_type = _TXT_DOC_TYPE_UNKNOWN

    recommended_extract_mode = "template_guided"
    if top_type == _TXT_DOC_TYPE_CITY_RANKING:
        recommended_extract_mode = "city_ranking_rows"
    elif top_type == _TXT_DOC_TYPE_AIR_OR_EPIDEMIC:
        recommended_extract_mode = "region_metric_rows"

    return {
        "doc_type": top_type,
        "confidence": round(confidence, 3),
        "reason": f"local score top={top_type}:{top_score:.1f}, gap={top_score - second_score:.1f}",
        "recommended_extract_mode": recommended_extract_mode,
        "scores": scores,
        "template_doc_type": template_type,
        "top_score": top_score,
        "score_gap": top_score - second_score,
    }


def _should_call_llm_for_txt_doc_type(local_result: Dict[str, Any], target_fields: Optional[List[str]] = None) -> bool:
    top_score = float(local_result.get("top_score", 0.0) or 0.0)
    score_gap = float(local_result.get("score_gap", 0.0) or 0.0)
    local_type = str(local_result.get("doc_type", "") or "")
    template_type = str(local_result.get("template_doc_type", "") or "")

    if top_score < 4.0:
        return True
    if score_gap < 1.5:
        return True
    if template_type and template_type != _TXT_DOC_TYPE_UNKNOWN and local_type != template_type and top_score < 7.0:
        return True
    if _normalize_target_fields(target_fields) and local_type == _TXT_DOC_TYPE_UNKNOWN:
        return True
    return False


def _classify_narrative_doc_type(
    parsed: Dict[str, Any],
    file_type: str,
    text_content: str,
    filename: str = "",
    target_fields: Optional[List[str]] = None,
) -> Dict[str, Any]:
    if str(file_type or "").lower() not in _TEXT_FRIENDLY_FILE_TYPES:
        return {
            "doc_type": _TXT_DOC_TYPE_UNKNOWN,
            "confidence": 0.0,
            "reason": "classification skipped for non-txt narrative file",
            "recommended_extract_mode": "template_guided",
            "classifier": "none",
        }

    title = _derive_narrative_title(parsed, text_content, fallback_name=filename)
    local_result = _classify_txt_document_type_locally(title, text_content, target_fields=target_fields)
    local_result["classifier"] = "local"

    if not _should_call_llm_for_txt_doc_type(local_result, target_fields=target_fields):
        return local_result

    try:
        from services.llm_service import llm_service

        llm_result = llm_service.classify_document_type(
            title=title,
            summary=_collect_narrative_summary(text_content),
            target_fields=_normalize_target_fields(target_fields),
            hint_sentences=[paragraph.get("text", "") for paragraph in (parsed.get("paragraphs", []) or [])[:3]],
            timeout_seconds=_LLM_TXT_DOC_CLASSIFY_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.debug(f"LLM txt document classification skipped: {exc}")
        llm_result = {}

    if not llm_result:
        return local_result

    llm_confidence = float(llm_result.get("confidence", 0.0) or 0.0)
    local_confidence = float(local_result.get("confidence", 0.0) or 0.0)
    if llm_confidence >= max(0.55, local_confidence - 0.05):
        llm_result["classifier"] = "llm"
        llm_result["local_fallback"] = local_result.get("doc_type", _TXT_DOC_TYPE_UNKNOWN)
        llm_result["template_doc_type"] = local_result.get("template_doc_type", _TXT_DOC_TYPE_UNKNOWN)
        return llm_result

    return local_result


def _extract_region_metric_rows_from_text(text: str, max_rows: Optional[int] = None) -> List[Dict[str, Any]]:
    if not text:
        return []

    segments = [segment.strip() for segment in re.split(r'[\n。！？!?]', text) if segment and segment.strip()]
    region_pattern = re.compile(
        r'^\s*([\u4e00-\u9fff]{2,12}(?:省|市|自治区|特别行政区|兵团))'
    )
    population_patterns = [
        r'(?:常住)?人口(?:约|达|达到|为)?\s*([0-9][0-9,]*(?:\.\d+)?\s*(?:万余人|万人|万|亿)?)',
        r'人口(?:约|达|达到|为)?\s*([0-9][0-9,]*(?:\.\d+)?\s*(?:万余人|万人|万|亿)?)',
    ]
    per_gdp_patterns = [
        r'人均\s*GDP(?:约|达|达到|高达|为)?\s*([0-9][0-9,]*(?:\.\d+)?\s*(?:万)?元)',
        r'人均[^0-9]{0,8}([0-9][0-9,]*(?:\.\d+)?\s*(?:万)?元)',
    ]
    test_patterns = [
        r'(?:核酸)?检测(?:量)?(?:约|达|达到|提升至|大幅提升至|单日)?\s*([0-9][0-9,]*(?:\.\d+)?\s*(?:万)?份)',
        r'当日(?:核酸)?检测量(?:约|达|达到)?\s*([0-9][0-9,]*(?:\.\d+)?\s*(?:万)?份)',
    ]
    case_patterns = [
        r'新增(?:本土)?确诊病例(?:为)?\s*([0-9][0-9,]*)\s*例',
        r'新增\s*([0-9][0-9,]*)\s*例本土确诊病例',
        r'新增\s*([0-9][0-9,]*)\s*例(?:境外输入)?确诊病例',
        r'报告\s*([0-9][0-9,]*)\s*例(?:境外输入)?确诊病例',
    ]
    zero_case_patterns = [
        r'零新增确诊病例',
        r'无新增确诊(?:与疑似)?病例',
        r'无新增病例',
        r'无疫情新增',
        r'全零报告',
    ]

    rows: List[Dict[str, Any]] = []
    seen = set()
    for segment in segments:
        if len(segment) < 18:
            continue
        region_match = region_pattern.match(segment)
        if not region_match:
            continue
        region = region_match.group(1).strip()
        population = _extract_narrative_number(segment, population_patterns)
        per_gdp = _extract_narrative_number(segment, per_gdp_patterns)
        daily_tests = _extract_narrative_number(segment, test_patterns)
        cases = _extract_narrative_number(segment, case_patterns)
        if not cases and any(re.search(pattern, segment) for pattern in zero_case_patterns):
            cases = "0"

        cells: Dict[str, str] = {"0": region}
        if population:
            cells["1"] = re.sub(r"\s+", "", population)
        if per_gdp:
            cells["2"] = re.sub(r"\s+", "", per_gdp)
        if daily_tests:
            cells["3"] = re.sub(r"\s+", "", daily_tests)
        if cases:
            cells["4"] = cases

        if len(cells) < 4:
            continue

        signature = tuple((key, cells[key]) for key in sorted(cells.keys(), key=int))
        if signature in seen:
            continue
        seen.add(signature)
        rows.append({"row_index": len(rows), "cells": cells, "source_text": segment[:200]})
        if max_rows is not None and len(rows) >= max_rows:
            break

    return rows


def _normalize_target_fields(target_fields: Optional[List[str]]) -> List[str]:
    normalized: List[str] = []
    seen = set()
    for field in target_fields or []:
        name = str(field or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        normalized.append(name)
    return normalized


def _normalize_field_key(text: str) -> str:
    return re.sub(r"[\s:：_\-()（）\[\]【】,.，/\\]+", "", str(text or "").strip()).lower()


_OVERBROAD_GENERIC_FIELD_KEYS = {
    _normalize_field_key("金额"),
    _normalize_field_key("城市名"),
}

_FIELD_ALIAS_LEXICON = {
    "GDP": ["GDP", "gdp", "地区生产总值", "国内生产总值", "生产总值"],
    "地区生产总值": ["地区生产总值", "国内生产总值", "生产总值", "GDP", "gdp"],
    "一般公共预算收入": ["一般公共预算收入", "公共预算收入", "财政收入", "预算收入"],
    "一般公共预算支出": ["一般公共预算支出", "公共预算支出", "财政支出", "预算支出"],
    "社会消费品零售总额": ["社会消费品零售总额", "消费品零售总额", "社会零售总额", "社零总额", "零售总额"],
    "常住人口": ["常住人口", "年末常住人口"],
    "常住人口城镇化率": ["常住人口城镇化率", "人口城镇化率", "城镇化率"],
    "优良天数": ["优良天数", "空气质量优良天数"],
    "优良率": ["优良率", "空气质量优良率", "空气质量达标率", "达标率"],
    "PM10": ["PM10", "pm10", "可吸入颗粒物", "可吸入颗粒物（PM10）"],
    "PM2.5": ["PM2.5", "PM25", "pm2.5", "pm25", "细颗粒物", "细颗粒物（PM2.5）"],
    "AQI": ["AQI", "aqi", "空气质量指数"],
    "O3": ["O3", "o3", "臭氧", "臭氧（O3）"],
    "SO2": ["SO2", "so2", "二氧化硫", "二氧化硫（SO2）"],
    "NO2": ["NO2", "no2", "二氧化氮", "二氧化氮（NO2）"],
    "病例数": ["病例数", "确诊病例", "新增病例", "感染者", "确诊人数"],
}

_FIELD_AMOUNT_HINTS = ("金额", "价格", "费用", "收入", "支出", "预算", "工资", "总值", "GDP", "零售总额", "投资")
_FIELD_PERCENT_HINTS = ("比例", "占比", "百分比", "增长率", "优良率", "城镇化率", "达标率", "率")
_FIELD_COUNT_HINTS = ("数量", "总量", "总数", "人数", "人口", "病例", "天数", "户数", "家数", "企业数")
_FIELD_AIR_HINTS = ("PM10", "PM2.5", "AQI", "O3", "SO2", "NO2", "浓度", "优良天数", "优良率")


def _field_matches_target(field_name: str, target_fields: Optional[List[str]]) -> bool:
    field_key = _normalize_field_key(field_name)
    if not field_key:
        return False

    for target in _normalize_target_fields(target_fields):
        target_key = _normalize_field_key(target)
        if not target_key:
            continue
        if field_key == target_key or field_key in target_key or target_key in field_key:
            return True

        overlap = 0
        for token in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", target_key):
            if token and token in field_key:
                overlap += 1
        if overlap >= 2:
            return True

    return False


def _iter_spreadsheet_tables(parsed: Dict[str, Any]) -> List[Dict[str, Any]]:
    tables: List[Dict[str, Any]] = []
    seen = set()
    for key in ("tables", "sheets"):
        for table in parsed.get(key, []) or []:
            headers = list(table.get("headers", []) or [])
            rows = list(table.get("rows", []) or [])
            if headers and rows:
                signature = (
                    tuple(str(header or "").strip() for header in headers[:32]),
                    tuple(
                        tuple(str(cell or "").strip() for cell in row[:16])
                        for row in rows[:3]
                    ),
                )
                if signature in seen:
                    continue
                seen.add(signature)
                tables.append(
                    {
                        "sheet_name": str(table.get("sheet_name") or table.get("name") or ""),
                        "headers": headers,
                        "rows": rows,
                    }
                )
    return tables


def _build_spreadsheet_text_excerpt(parsed: Dict[str, Any], target_fields: Optional[List[str]] = None) -> str:
    tables = _iter_spreadsheet_tables(parsed)
    cleaned_targets = _normalize_target_fields(target_fields)
    if not tables:
        return str(parsed.get("full_text") or parsed.get("text_content") or parsed.get("content") or "").strip()[:4000]

    lines: List[str] = []
    for table in tables[:3]:
        headers = [str(header or "").strip() for header in table.get("headers", [])]
        rows = table.get("rows", []) or []
        if not headers or not rows:
            continue

        candidate_indices = [
            idx for idx, header in enumerate(headers)
            if not cleaned_targets or _field_matches_target(header, cleaned_targets)
        ]
        if not candidate_indices:
            candidate_indices = list(range(min(len(headers), 6)))

        lines.append(f"工作表: {table.get('sheet_name') or 'Sheet'}")
        lines.append("表头: " + " | ".join(headers[idx] for idx in candidate_indices[:8] if idx < len(headers)))
        for row in rows[:12]:
            selected = [
                str(row[idx] or "").strip()
                for idx in candidate_indices[:8]
                if idx < len(row) and str(row[idx] or "").strip()
            ]
            if selected:
                lines.append(" | ".join(selected))
        if len("\n".join(lines)) >= 5000:
            break

    excerpt = "\n".join(lines).strip()
    return excerpt[:5000]


def _extract_spreadsheet_structured_items(
    parsed: Dict[str, Any],
    target_fields: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    cleaned_targets = _normalize_target_fields(target_fields)
    tables = _iter_spreadsheet_tables(parsed)
    if not tables:
        return []

    max_rows_per_table = 18 if cleaned_targets else 8
    max_items = 220 if cleaned_targets else 96
    max_values_per_header = 12 if cleaned_targets else 4

    items: List[Dict[str, Any]] = []
    seen = set()
    per_header_counts: Dict[str, int] = {}

    for table in tables:
        headers = [str(header or "").strip() for header in table.get("headers", [])]
        rows = table.get("rows", []) or []
        if not headers or not rows:
            continue

        if cleaned_targets:
            candidate_indices = [idx for idx, header in enumerate(headers) if _field_matches_target(header, cleaned_targets)]
        else:
            candidate_indices = [
                idx for idx, header in enumerate(headers)
                if str(header or "").strip() and len(str(header or "").strip()) <= 40
            ][:6]

        if not candidate_indices:
            continue

        for row in rows[:max_rows_per_table]:
            source_text_parts = []
            for idx in candidate_indices:
                if idx >= len(row) or idx >= len(headers):
                    continue
                field_name = str(headers[idx] or "").strip()
                field_value = str(row[idx] or "").strip()
                if not field_name or not field_value:
                    continue
                if cleaned_targets and not _field_matches_target(field_name, cleaned_targets):
                    continue
                if per_header_counts.get(field_name, 0) >= max_values_per_header:
                    continue
                key = (field_name, field_value)
                if key in seen:
                    continue

                seen.add(key)
                per_header_counts[field_name] = per_header_counts.get(field_name, 0) + 1
                source_text_parts.append(f"{field_name}: {field_value}")
                items.append(
                    {
                        "category": _table_header_category(field_name, field_value),
                        "field_name": field_name,
                        "field_value": field_value,
                        "source_text": " | ".join(source_text_parts)[:200],
                        "confidence": 0.92 if cleaned_targets else 0.85,
                    }
                )
                if len(items) >= max_items:
                    return items

    return items


def _spreadsheet_structured_fallback_needed(
    structured_results: List[Dict[str, Any]],
    target_fields: Optional[List[str]] = None,
) -> bool:
    cleaned_targets = _normalize_target_fields(target_fields)
    if not structured_results:
        return True
    if not cleaned_targets:
        return False

    matched_targets = {
        target
        for target in cleaned_targets
        if any(_field_matches_target(item.get("field_name", ""), [target]) for item in structured_results)
    }
    minimum_matches = 1 if len(cleaned_targets) <= 4 else min(3, max(1, len(cleaned_targets) // 4))
    return len(matched_targets) < minimum_matches


def _narrow_generic_results_to_targets(
    structured_results: List[Dict[str, Any]],
    kv_results: List[Dict[str, Any]],
    entity_results: List[Dict[str, Any]],
    target_fields: Optional[List[str]] = None,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    cleaned_fields = _normalize_target_fields(target_fields)
    if not cleaned_fields:
        return structured_results, kv_results, entity_results

    def keep_structured(item: Dict[str, Any]) -> bool:
        return _field_matches_target(item.get("field_name", ""), cleaned_fields) or float(item.get("confidence", 0.0) or 0.0) >= 0.9

    def keep_generic(item: Dict[str, Any]) -> bool:
        return _field_matches_target(item.get("field_name", ""), cleaned_fields)

    narrowed_structured = [item for item in structured_results if keep_structured(item)]
    narrowed_kv = [item for item in kv_results if keep_generic(item)]
    narrowed_entities = [item for item in entity_results if keep_generic(item)]
    return narrowed_structured, narrowed_kv, narrowed_entities


def _build_target_search_segments(text_content: str) -> List[str]:
    base_segments = [
        segment.strip()
        for segment in re.split(r"[\n\r。；;]+", str(text_content or ""))
        if segment and segment.strip()
    ]
    if not base_segments:
        return []

    deduped: List[str] = []
    seen = set()
    for index, segment in enumerate(base_segments):
        candidates = [segment]
        if index + 1 < len(base_segments):
            candidates.append(f"{segment} {base_segments[index + 1]}")
        if index + 2 < len(base_segments):
            candidates.append(f"{segment} {base_segments[index + 1]} {base_segments[index + 2]}")

        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            deduped.append(candidate)
    return deduped


def _build_field_alias_candidates(field_name: str) -> List[str]:
    original_name = str(field_name or "").strip()
    normalized_name = _normalize_field_key(original_name)
    if not normalized_name:
        return []

    aliases = {original_name}
    for anchor, values in _FIELD_ALIAS_LEXICON.items():
        normalized_anchor = _normalize_field_key(anchor)
        normalized_values = [_normalize_field_key(value) for value in values]
        if (
            normalized_anchor in normalized_name
            or normalized_name in normalized_anchor
            or any(value and (value in normalized_name or normalized_name in value) for value in normalized_values)
        ):
            aliases.update(values)

    if "gdp" in normalized_name or "生产总值" in original_name:
        aliases.update(["GDP", "gdp", "地区生产总值", "国内生产总值", "生产总值"])
    if "一般公共预算收入" in original_name or "财政收入" in original_name:
        aliases.update(["一般公共预算收入", "公共预算收入", "财政收入", "预算收入"])
    if "社会消费品零售总额" in original_name or "零售总额" in original_name:
        aliases.update(["社会消费品零售总额", "消费品零售总额", "社会零售总额", "社零总额", "零售总额"])
    if "城镇化率" in original_name:
        aliases.update(["常住人口城镇化率", "人口城镇化率", "城镇化率"])
    if "常住人口" in original_name:
        aliases.update(["常住人口", "年末常住人口", "人口"])
    if "优良率" in original_name:
        aliases.update(["优良率", "空气质量优良率", "空气质量达标率", "达标率"])
    if "优良天数" in original_name:
        aliases.update(["优良天数", "空气质量优良天数"])
    if "pm10" in normalized_name:
        aliases.update(["PM10", "pm10", "可吸入颗粒物", "可吸入颗粒物（PM10）"])
    if "pm25" in normalized_name or "pm2.5" in original_name.lower():
        aliases.update(["PM2.5", "PM25", "pm2.5", "pm25", "细颗粒物", "细颗粒物（PM2.5）"])

    cleaned_aliases: List[str] = []
    seen = set()
    for alias in aliases:
        alias_text = str(alias or "").strip()
        alias_key = _normalize_field_key(alias_text)
        if not alias_text or not alias_key or alias_key in seen:
            continue
        seen.add(alias_key)
        cleaned_aliases.append(alias_text)
    cleaned_aliases.sort(key=lambda value: len(_normalize_field_key(value)), reverse=True)
    return cleaned_aliases


def _infer_target_value_kind(field_name: str) -> str:
    name = str(field_name or "")
    normalized_name = _normalize_field_key(name)
    if not normalized_name:
        return "generic"

    if any(token.lower() in normalized_name for token in ("pm10", "pm25", "aqi", "o3", "so2", "no2")):
        return "air_metric"
    if any(token.lower() in name.lower() for token in _FIELD_PERCENT_HINTS):
        return "percentage"
    if any(token.lower() in name.lower() for token in _FIELD_AMOUNT_HINTS):
        return "amount"
    if any(token.lower() in name.lower() for token in _FIELD_COUNT_HINTS):
        return "count"
    if any(token in name for token in ("日期", "时间", "年份", "月份")):
        return "date"
    return "generic"


def _score_segment_for_target_field(segment: str, field_name: str, aliases: List[str], value_kind: str) -> float:
    normalized_segment = _normalize_field_key(segment)
    if not normalized_segment:
        return -1.0

    score = 0.0
    field_key = _normalize_field_key(field_name)
    exact_field_hit = False
    if field_key and field_key in normalized_segment:
        score += 5.5
        exact_field_hit = True

    alias_hits = 0
    for alias in aliases:
        alias_key = _normalize_field_key(alias)
        if not alias_key:
            continue
        if alias_key in normalized_segment:
            alias_hits += 1
            score += 4.0 if alias_key == field_key else 2.4

    if value_kind in {"amount", "percentage", "count", "air_metric", "date"} and alias_hits == 0 and not exact_field_hit:
        return -1.0

    token_candidates = set()
    for alias in aliases[:4]:
        for token in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,4}", alias):
            normalized_token = _normalize_field_key(token)
            if len(normalized_token) >= 2:
                token_candidates.add(normalized_token)
    token_hits = sum(1 for token in token_candidates if token in normalized_segment)
    score += min(token_hits, 4) * 0.55

    for alias in aliases[:4]:
        if re.search(
            rf"{re.escape(alias)}[^。；;\n]{{0,8}}([+-]?\d[\d,]*(?:\.\d+)?\s*(?:%|个百分点|万亿元|亿元|万元|元|万人|人|天|例|家|户|个|微克/立方米)?)",
            segment,
            re.IGNORECASE,
        ):
            score += 2.2
            break

    if any(alias in segment for alias in aliases[:3]) and re.search(r"(?:计算|口径)", segment):
        score -= 1.6

    if "优良率" in field_name or "优良天数" in field_name:
        if "空气质量" in segment:
            score += 2.4
        if "水质" in segment and "空气质量" not in segment:
            score -= 1.8

    if value_kind in {"amount", "percentage", "count", "air_metric"} and re.search(r"\d", segment):
        score += 1.8
    if value_kind == "percentage" and re.search(r"(?:%|百分点)", segment):
        score += 1.4
    if value_kind == "amount" and re.search(r"(?:万亿元|亿元|万元|元)", segment):
        score += 1.4
    if value_kind == "count" and re.search(r"(?:万人|人|天|例|家|户|个)", segment):
        score += 1.2
    if value_kind == "air_metric" and re.search(r"(?:微克/立方米|AQI|优良率|优良天数|天)", segment, re.IGNORECASE):
        score += 1.5

    if segment.startswith("[") or segment.startswith("注：") or segment.startswith("注:"):
        score -= 2.5
    if "修订" in segment or "注释" in segment:
        score -= 1.2

    return score


def _normalize_extracted_target_value(value: str, value_kind: str) -> str:
    normalized_value = str(value or "").strip().strip("：:，,。；;、")
    normalized_value = re.sub(r"\s+", "", normalized_value)
    if value_kind == "percentage" and re.fullmatch(r"[+-]?\d[\d,]*(?:\.\d+)?", normalized_value):
        number = normalized_value.replace(",", "")
        try:
            if float(number) <= 100:
                normalized_value = f"{normalized_value}%"
        except ValueError:
            pass
    return normalized_value


def _is_bad_target_value(field_name: str, value: str, value_kind: str, segment: str) -> bool:
    cleaned_value = str(value or "").strip()
    if not cleaned_value:
        return True
    if len(cleaned_value) > 80:
        return True

    field_key = _normalize_field_key(field_name)
    value_key = _normalize_field_key(cleaned_value)
    if value_key == field_key or cleaned_value in field_name:
        return True

    if value_kind == "generic" and len(cleaned_value) <= 1:
        return True

    pure_number = cleaned_value.replace(",", "").replace("%", "")
    if value_kind in {"amount", "count", "air_metric"} and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", pure_number):
        try:
            number = float(pure_number)
        except ValueError:
            number = 0.0
        if value_kind == "amount" and number < 10 and not re.search(r"(?:万亿元|亿元|万元|元)", segment):
            return True
        if value_kind == "count" and number < 1:
            return True
        if value_kind == "air_metric" and number <= 0:
            return True

    if value_kind == "percentage" and not re.search(r"(?:%|百分点)", cleaned_value):
        pure_number = cleaned_value.replace(",", "")
        if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", pure_number):
            return True
        try:
            if float(pure_number) > 100:
                return True
        except ValueError:
            return True

    if value_kind == "date" and not re.search(r"\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?", cleaned_value):
        return True

    return False


def _extract_value_from_segment_for_field(segment: str, field_name: str, aliases: List[str]) -> str:
    value_kind = _infer_target_value_kind(field_name)
    patterns_by_kind = {
        "percentage": [
            r"([+-]?\d[\d,]*(?:\.\d+)?\s*(?:%|个百分点))",
            r"([+-]?\d[\d,]*(?:\.\d+)?)",
        ],
        "amount": [
            r"([+-]?\d[\d,]*(?:\.\d+)?\s*(?:万亿元|亿元|万元|元))",
            r"([+-]?\d[\d,]*(?:\.\d+)?)",
        ],
        "count": [
            r"([+-]?\d[\d,]*(?:\.\d+)?\s*(?:万人|人|天|例|家|户|个|件|吨|千瓦时))",
            r"([+-]?\d[\d,]*(?:\.\d+)?)",
        ],
        "air_metric": [
            r"([+-]?\d[\d,]*(?:\.\d+)?\s*(?:微克/立方米|天|%))",
            r"([+-]?\d[\d,]*(?:\.\d+)?)",
        ],
        "date": [
            r"(\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?)",
        ],
        "generic": [
            r"([+-]?\d[\d,]*(?:\.\d+)?(?:%|万亿元|亿元|万元|元|万人|人|天|例|家|户|个)?)",
        ],
    }

    candidate_values: List[str] = []
    for alias in aliases:
        for prefix_pattern in (
            rf"{re.escape(alias)}[^。；;\n]{{0,24}}?(?:为|达|是|有|占|同比|下降|增长)?\s*",
            rf"(?:全年|年末|全市|全省|全国)?[^。；;\n]{{0,12}}?{re.escape(alias)}[^。；;\n]{{0,24}}?(?:为|达|是|有|占|同比|下降|增长)?\s*",
        ):
            for value_pattern in patterns_by_kind.get(value_kind, patterns_by_kind["generic"]):
                match = re.search(prefix_pattern + value_pattern, segment, re.IGNORECASE)
                if not match:
                    continue
                value = _normalize_extracted_target_value(match.group(1), value_kind)
                if not _is_bad_target_value(field_name, value, value_kind, segment):
                    candidate_values.append(value)

    if candidate_values:
        return sorted(candidate_values, key=len, reverse=True)[0]

    if value_kind == "generic":
        fallback_match = re.search(patterns_by_kind[value_kind][0], segment, re.IGNORECASE)
        if fallback_match:
            value = _normalize_extracted_target_value(fallback_match.group(1), value_kind)
            if not _is_bad_target_value(field_name, value, value_kind, segment):
                return value

    return ""


def _extract_local_targeted_items(
    text_content: str,
    filename: str,
    target_fields: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    cleaned_fields = _normalize_target_fields(target_fields)
    if not cleaned_fields or not str(text_content or "").strip():
        return []

    segments = _build_target_search_segments(text_content)
    items: List[Dict[str, Any]] = []
    seen = set()

    for field_name in cleaned_fields:
        aliases = _build_field_alias_candidates(field_name)
        if not aliases:
            continue

        value_kind = _infer_target_value_kind(field_name)
        candidate_segments: List[tuple[float, str]] = []
        for segment in segments:
            score = _score_segment_for_target_field(segment, field_name, aliases, value_kind)
            if score < 3.5:
                continue
            candidate_segments.append((score, segment))

        if not candidate_segments:
            continue

        extracted_value = ""
        matched_segment = ""
        confidence = 0.82
        for score, segment in sorted(candidate_segments, key=lambda item: item[0], reverse=True)[:6]:
            candidate_value = _extract_value_from_segment_for_field(segment, field_name, aliases)
            if not candidate_value:
                continue
            extracted_value = candidate_value
            matched_segment = segment
            confidence = round(min(0.8 + min(score, 8.0) * 0.02, 0.96), 2)
            break

        if not extracted_value or not matched_segment:
            continue

        key = (field_name, extracted_value)
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "category": "模板定向-本地定位",
                "field_name": field_name,
                "field_value": extracted_value,
                "source_text": f"{filename}: {matched_segment[:180]}",
                "confidence": confidence,
            }
        )

    return items


def _extract_template_targeted_items(
    text_content: str,
    filename: str,
    target_fields: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    cleaned_fields = _normalize_target_fields(target_fields)
    if not cleaned_fields or _count_textual_chars(text_content) <= 0:
        return []

    local_items = _extract_local_targeted_items(text_content, filename, cleaned_fields)

    # Use longer timeout for long narrative text — LLM inference takes
    # more time on larger inputs.  The 18s value matches the system-wide
    # DOC_OP_LLM_TIMEOUT_SECONDS already validated in production.
    # We use text length (not filename) because filename may be the
    # template name rather than the source document name.
    needs_long_timeout = _count_textual_chars(text_content) > 6000
    effective_timeout = _LLM_TXT_TEMPLATE_TIMEOUT_SECONDS if needs_long_timeout else _LLM_TEMPLATE_TIMEOUT_SECONDS

    try:
        from services.llm_service import llm_service

        llm_items = llm_service.extract_targeted_key_info(
            cleaned_fields,
            text_content[: min(len(text_content), MAX_CHUNK_SIZE)],
            filename=filename,
            timeout_seconds=effective_timeout,
        )
        merged = _merge_results_with_priority(llm_items, local_items)
        # Post-normalize: recover full value expressions from source text.
        for item in merged:
            original_value = str(item.get("field_value", "") or "")
            item_source = str(item.get("source_text", "") or "")
            normalized = _post_normalize_extracted_value(
                str(item.get("field_name", "") or ""),
                original_value,
                item_source if item_source else text_content[:2000],
            )
            if normalized != original_value:
                item["field_value"] = normalized
        return merged
    except Exception as exc:
        logger.warning(f"Template-targeted extraction failed: {exc}")
        return local_items


def _merge_results_with_priority(
    prioritized_results: List[Dict[str, Any]],
    regular_results: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    seen = set()

    for item in prioritized_results + regular_results:
        field_name = str(item.get("field_name", "") or "").strip()
        field_value = str(item.get("field_value", "") or "").strip()
        if not field_name or not field_value:
            continue
        key = (field_name, field_value)
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)

    return merged


def _should_skip_generic_llm_fallback_for_target_coverage(
    target_fields: Optional[List[str]],
    template_targeted_results: List[Dict[str, Any]],
    corroboration_results: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    assessment = _assess_template_guided_fallback_strategy(
        target_fields,
        template_targeted_results,
        corroboration_results=corroboration_results,
    )
    return bool(assessment.get("should_skip_generic_fallback"))


def _normalize_field_value(text: str) -> str:
    value = str(text or "").strip().lower()
    value = value.replace("％", "%")
    value = re.sub(r"[\s,，:：;；/\\]+", "", value)
    return value



def _post_normalize_extracted_value(
    field_name: str,
    field_value: str,
    source_text: str,
) -> str:
    """Attempt to recover the full value expression from source text.

    When the LLM strips units or prefixes (e.g. returns "16.2" instead
    of "增长16.2%"), this function searches the source text for a
    longer expression that contains the extracted number and restores it.

    The logic is domain-agnostic: it simply looks for the extracted
    number surrounded by common Chinese numeric modifiers and units,
    making it safe for any document type.
    """
    value = str(field_value or "").strip()
    source = str(source_text or "")
    if not value or not source:
        return value

    # Only attempt recovery for numeric-looking values that lack units.
    core_number = re.sub(r"[^\d.,-]", "", value)
    if not core_number or not re.search(r"\d", core_number):
        return value  # Not numeric, nothing to recover.

    # If value already has Chinese units / percent, it is likely complete.
    if re.search(r"[一-鿿%％]", value):
        return value

    # Build a pattern to find the number with surrounding context in source.
    escaped_number = re.escape(core_number)
    # Allow optional prefix (e.g. 增长/下降/约) and suffix (units).
    recovery_pattern = (
        r"([一-鿿]{0,4})"  # optional prefix like 增长/下降/约
        + escaped_number
        + r"(\s*[一-鿿/%％°]{1,8})"  # required unit suffix
    )
    match = re.search(recovery_pattern, source)
    if match:
        full_expr = match.group(0).strip()
        if len(full_expr) > len(value) and len(full_expr) <= len(value) + 12:
            return full_expr

    return value


def _is_high_risk_target_field(field_name: str, field_value: str = "") -> bool:
    name = str(field_name or "")
    value = str(field_value or "")
    risky_tokens = (
        "金额", "价格", "费用", "收入", "支出", "预算", "工资",
        "日期", "时间", "年份", "月份", "天数",
        "比例", "占比", "百分比", "增长率", "优良率", "率",
        "数量", "总量", "总数", "人数", "人口", "面积", "病例", "次数",
        "gdp", "同比", "环比",
    )
    if any(token.lower() in name.lower() for token in risky_tokens):
        return True
    if re.search(r"\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?", value):
        return True
    if re.search(r"[+-]?\d[\d,]*(?:\.\d+)?\s*(?:%|元|万元|亿元|万亿|人|例|次|天|户|家|亩|公里)?$", value):
        return True
    return False


def _looks_like_high_risk_value(field_name: str, field_value: str) -> bool:
    field_name = str(field_name or "")
    value = str(field_value or "").strip()
    if not value:
        return False

    if any(token in field_name for token in ("日期", "时间", "年份", "月份")):
        return bool(re.search(r"\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?", value))
    if any(token in field_name for token in ("比例", "占比", "百分比", "增长率", "优良率", "率")):
        return bool(re.search(r"[+-]?\d[\d,]*(?:\.\d+)?\s*(?:%|％|个百分点)$", value))
    if any(token.lower() in field_name.lower() for token in ("金额", "价格", "费用", "收入", "支出", "预算", "工资", "gdp")):
        return bool(re.search(r"[+-]?\d[\d,]*(?:\.\d+)?\s*(?:元|万元|亿元|万亿)?$", value))
    if any(token in field_name for token in ("数量", "总量", "总数", "人数", "人口", "面积", "病例", "次数", "天数")):
        return bool(re.search(r"[+-]?\d[\d,]*(?:\.\d+)?\s*(?:人|例|次|天|户|家|亩|公里|万|亿)?$", value))
    return True


def _has_supporting_result(
    target_field: str,
    field_value: str,
    corroboration_results: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    if not corroboration_results:
        return False

    target_value = _normalize_field_value(field_value)
    if not target_value:
        return False

    for item in corroboration_results:
        if not _field_matches_target(item.get("field_name", ""), [target_field]):
            continue
        candidate_value = _normalize_field_value(item.get("field_value", ""))
        if not candidate_value:
            continue
        if candidate_value == target_value or candidate_value in target_value or target_value in candidate_value:
            return True
    return False


def _collect_template_target_items_by_field(
    target_fields: Optional[List[str]],
    template_targeted_results: List[Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    cleaned_fields = _normalize_target_fields(target_fields)
    grouped: Dict[str, List[Dict[str, Any]]] = {field: [] for field in cleaned_fields}
    if not cleaned_fields or not template_targeted_results:
        return grouped

    for item in template_targeted_results:
        item_field = str(item.get("field_name", "") or "").strip()
        if not item_field:
            continue
        for target in cleaned_fields:
            if _field_matches_target(item_field, [target]):
                grouped.setdefault(target, []).append(item)
                break
    return grouped


def _assess_template_guided_fallback_strategy(
    target_fields: Optional[List[str]],
    template_targeted_results: List[Dict[str, Any]],
    corroboration_results: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    cleaned_fields = _normalize_target_fields(target_fields)
    if not cleaned_fields or not template_targeted_results:
        return {
            "coverage": 0.0,
            "matched_fields": [],
            "strong_fields": [],
            "suspicious_fields": [],
            "should_skip_generic_fallback": False,
            "should_verify_suspicious_fields": False,
        }

    grouped = _collect_template_target_items_by_field(cleaned_fields, template_targeted_results)
    matched_fields = [target for target, items in grouped.items() if items]
    strong_fields = [
        target
        for target, items in grouped.items()
        if any(float(item.get("confidence", 0.0) or 0.0) >= 0.9 for item in items)
    ]

    suspicious_fields: List[str] = []
    for target, items in grouped.items():
        if not items:
            continue
        distinct_values = []
        seen_values = set()
        for item in items:
            normalized = _normalize_field_value(item.get("field_value", ""))
            if not normalized or normalized in seen_values:
                continue
            seen_values.add(normalized)
            distinct_values.append(str(item.get("field_value", "") or "").strip())

        best_confidence = max(float(item.get("confidence", 0.0) or 0.0) for item in items)
        has_conflict = len(distinct_values) > 1
        high_risk = any(_is_high_risk_target_field(target, value) for value in distinct_values) or _is_high_risk_target_field(target)
        has_malformed_value = high_risk and any(not _looks_like_high_risk_value(target, value) for value in distinct_values)
        lacks_support = bool(corroboration_results) and high_risk and not any(
            _has_supporting_result(target, value, corroboration_results)
            for value in distinct_values
        )
        low_confidence = best_confidence < 0.9

        if has_conflict or low_confidence or has_malformed_value or lacks_support:
            suspicious_fields.append(target)

    coverage = len(matched_fields) / max(len(cleaned_fields), 1)
    if len(cleaned_fields) <= 3:
        high_coverage = len(matched_fields) == len(cleaned_fields)
    else:
        high_coverage = coverage >= 0.6 and len(strong_fields) >= max(2, len(cleaned_fields) // 2)

    return {
        "coverage": coverage,
        "matched_fields": matched_fields,
        "strong_fields": strong_fields,
        "suspicious_fields": suspicious_fields,
        "should_skip_generic_fallback": high_coverage and not suspicious_fields,
        "should_verify_suspicious_fields": high_coverage and bool(suspicious_fields),
    }


def _build_target_verification_context(
    text_content: str,
    field_name: str,
    known_values: Optional[List[str]] = None,
    window: int = 220,
) -> str:
    text = str(text_content or "")
    if not text:
        return ""

    markers = [str(field_name or "").strip()]
    for value in known_values or []:
        normalized = str(value or "").strip()
        if normalized and normalized not in markers:
            markers.append(normalized)

    windows: List[str] = []
    seen_spans = set()
    for marker in markers:
        if not marker:
            continue
        for match in re.finditer(re.escape(marker), text, re.IGNORECASE):
            start = max(0, match.start() - window)
            end = min(len(text), match.end() + window)
            span = (start, end)
            if span in seen_spans:
                continue
            seen_spans.add(span)
            snippet = text[start:end].strip()
            if snippet:
                windows.append(snippet)
            if len(windows) >= 3:
                break
        if len(windows) >= 3:
            break

    if not windows:
        return text[:2200]
    return "\n...\n".join(windows)[:2200]


def _replace_target_field_items(
    template_targeted_results: List[Dict[str, Any]],
    target_field: str,
    replacement_item: Dict[str, Any],
) -> List[Dict[str, Any]]:
    # Count distinct values for this field to distinguish single-value conflicts
    # from multi-value vertical fields.
    field_items = [
        item for item in template_targeted_results
        if _field_matches_target(item.get("field_name", ""), [target_field])
    ]
    distinct_values = set()
    for item in field_items:
        v = _normalize_field_value(item.get("field_value", ""))
        if v:
            distinct_values.add(v)

    if len(distinct_values) <= 2:
        # Single-value or binary conflict: traditional replacement (designed for
        # horizontal templates where each field has one correct answer).
        remaining = [
            item
            for item in template_targeted_results
            if not _field_matches_target(item.get("field_name", ""), [target_field])
        ]
        remaining.append(replacement_item)
        return _merge_results_with_priority(remaining, [])

    # Multi-value field (vertical template, e.g. 指标名称 with ~15 values):
    # Do NOT replace all values. Only ensure the verified value is present.
    replacement_normalized = _normalize_field_value(replacement_item.get("field_value", ""))
    already_exists = any(
        _normalize_field_value(item.get("field_value", "")) == replacement_normalized
        for item in field_items
    )
    if already_exists:
        return template_targeted_results  # Verified value already present
    return template_targeted_results + [replacement_item]


def _verify_suspicious_target_fields(
    text_content: str,
    filename: str,
    target_fields: Optional[List[str]],
    template_targeted_results: List[Dict[str, Any]],
    suspicious_fields: Optional[List[str]] = None,
) -> tuple[List[Dict[str, Any]], List[str]]:
    cleaned_suspicious = _normalize_target_fields(suspicious_fields)
    if not cleaned_suspicious or not template_targeted_results or not str(text_content or "").strip():
        return template_targeted_results, []

    grouped = _collect_template_target_items_by_field(target_fields, template_targeted_results)

    try:
        from services.llm_service import llm_service
    except Exception as exc:
        logger.warning(f"Template-guided verification unavailable: {exc}")
        return template_targeted_results, []

    verified_results = list(template_targeted_results)
    verified_fields: List[str] = []

    for target in cleaned_suspicious:
        items = grouped.get(target, [])
        if not items:
            continue
        current_values: List[str] = []
        seen_values = set()
        for item in items:
            value = str(item.get("field_value", "") or "").strip()
            normalized = _normalize_field_value(value)
            if not value or not normalized or normalized in seen_values:
                continue
            seen_values.add(normalized)
            current_values.append(value)

        context = _build_target_verification_context(text_content, target, current_values)
        if not context:
            continue

        anchor_text = "; ".join(current_values[:3])
        extracted_candidates = llm_service.extract_field_candidates(
            target,
            context,
            anchor_text=anchor_text,
            max_candidates=3 if _is_high_risk_target_field(target) else 2,
            timeout_seconds=_LLM_TEMPLATE_TIMEOUT_SECONDS,
        )

        candidate_pool: List[str] = []
        seen_candidates = set()
        for value in current_values + extracted_candidates:
            candidate = str(value or "").strip()
            normalized = _normalize_field_value(candidate)
            if not candidate or not normalized or normalized in seen_candidates:
                continue
            seen_candidates.add(normalized)
            candidate_pool.append(candidate)

        if not candidate_pool:
            continue

        resolved_value = llm_service.resolve_field_conflict(
            target,
            candidate_pool,
            context,
            anchor_text=anchor_text,
            timeout_seconds=_LLM_TEMPLATE_TIMEOUT_SECONDS,
        )
        if not resolved_value and len(candidate_pool) == 1:
            resolved_value = candidate_pool[0]
        if not resolved_value:
            continue

        matched_existing = next(
            (
                item for item in items
                if _normalize_field_value(item.get("field_value", "")) == _normalize_field_value(resolved_value)
            ),
            None,
        )
        replacement = dict(matched_existing or {})
        replacement["category"] = replacement.get("category") or "模板定向复核"
        replacement["field_name"] = replacement.get("field_name") or target
        replacement["field_value"] = resolved_value
        replacement["source_text"] = f"{filename}: {target} verified"
        replacement["confidence"] = max(float(replacement.get("confidence", 0.0) or 0.0), 0.97)

        verified_results = _replace_target_field_items(verified_results, target, replacement)
        verified_fields.append(target)

    return verified_results, verified_fields


def _rows_to_extracted_items(rows: List[Dict[str, Any]], headers: List[str], confidence: float = 0.88) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    seen = set()
    for row in rows:
        cells = row.get("cells", {}) or {}
        source_text = str(row.get("source_text", "") or "")
        for idx_str, value in cells.items():
            try:
                idx = int(idx_str)
            except (TypeError, ValueError):
                continue
            if idx >= len(headers):
                continue
            field_name = headers[idx]
            field_value = str(value or "").strip()
            if not field_name or not field_value:
                continue
            key = (field_name, field_value)
            if key in seen:
                continue
            seen.add(key)
            items.append(
                {
                    "category": _table_header_category(field_name, field_value),
                    "field_name": field_name,
                    "field_value": field_value,
                    "source_text": source_text,
                    "confidence": confidence,
                }
            )
    return items


def _extract_narrative_structured_items(
    parsed: Dict[str, Any],
    file_type: str,
    text_content: str,
    doc_type: str = _TXT_DOC_TYPE_UNKNOWN,
) -> List[Dict[str, Any]]:
    if not _is_narrative_text_document(parsed, file_type, text_content):
        return []

    items: List[Dict[str, Any]] = []
    seen = set()
    normalized_file_type = str(file_type or "").lower()

    should_try_city_rows = normalized_file_type not in _TEXT_FRIENDLY_FILE_TYPES or doc_type == _TXT_DOC_TYPE_CITY_RANKING
    should_try_region_rows = normalized_file_type not in _TEXT_FRIENDLY_FILE_TYPES or doc_type == _TXT_DOC_TYPE_AIR_OR_EPIDEMIC

    if should_try_city_rows:
        try:
            from services.table_fill_service import _extract_city_economy_rows_from_text

            economy_rows = _extract_city_economy_rows_from_text(text_content, _CITY_ECONOMY_FIELD_HEADERS, max_rows=120)
            for item in _rows_to_extracted_items(economy_rows, _CITY_ECONOMY_FIELD_HEADERS, confidence=0.9):
                key = (item["field_name"], item["field_value"])
                if key in seen:
                    continue
                seen.add(key)
                items.append(item)
        except Exception as exc:
            logger.debug(f"Local city-economy narrative extraction skipped: {exc}")

    if should_try_region_rows:
        epidemic_rows = _extract_region_metric_rows_from_text(text_content, max_rows=120)
        for item in _rows_to_extracted_items(epidemic_rows, _REGION_FIELD_HEADERS, confidence=0.88):
            key = (item["field_name"], item["field_value"])
            if key in seen:
                continue
            seen.add(key)
            items.append(item)

    return items


def _suppress_overbroad_generic_items(
    items: List[Dict[str, Any]],
    target_fields: Optional[List[str]] = None,
    doc_type: str = _TXT_DOC_TYPE_UNKNOWN,
) -> List[Dict[str, Any]]:
    cleaned_targets = _normalize_target_fields(target_fields)
    if not items:
        return []

    if doc_type not in {
        _TXT_DOC_TYPE_STAT_BULLETIN,
        _TXT_DOC_TYPE_INDUSTRY_REPORT,
        _TXT_DOC_TYPE_UNKNOWN,
    }:
        return items

    filtered: List[Dict[str, Any]] = []
    for item in items:
        field_name = str(item.get("field_name", "") or "").strip()
        field_key = _normalize_field_key(field_name)
        if field_key in _OVERBROAD_GENERIC_FIELD_KEYS and not _field_matches_target(field_name, cleaned_targets):
            continue
        filtered.append(item)
    return filtered


def _estimate_text_coverage(
    results: List[Dict[str, Any]],
    text_content: str,
    n_buckets: int = 10,
) -> float:
    """Estimate what fraction of the document is represented by extracted items.

    Divides the text into *n_buckets* equal-sized regions and checks how many
    regions contain at least one extracted value.  Returns a ratio in [0, 1].

    This is the industry-standard "Confidence-Aware Gating" approach: the
    extraction pipeline should not rely solely on *item count* to decide
    whether an LLM supplement is needed — it must also check whether the
    items are evenly distributed across the text.
    """
    total_len = len(text_content)
    if total_len == 0:
        return 1.0
    bucket_size = max(1, total_len // n_buckets)
    covered: set[int] = set()
    for item in results:
        val = str(item.get("field_value", "") or "").strip()
        if len(val) < 3:
            continue
        pos = text_content.find(val)
        if pos >= 0:
            covered.add(pos // bucket_size)
    return len(covered) / n_buckets


def _should_use_llm_semantic_fallback(
    parsed: Dict[str, Any],
    file_type: str,
    text_content: str,
    structured_results: List[Dict],
    kv_results: List[Dict],
    entity_results: List[Dict],
    all_results: List[Dict],
    extract_profile: str,
) -> bool:
    # Fast mode: skip LLM only when regex produced enough results.
    # If extraction failed badly (< 6 items), still allow LLM fallback
    # to avoid returning empty/garbage data to the user.
    if extract_profile == "fast" and len(all_results) >= 6:
        return False
    if _count_textual_chars(text_content) < 120:
        return False

    narrative_text = _is_narrative_text_document(parsed, file_type, text_content)
    visual_heavy = _is_visual_heavy_document(parsed, file_type, text_content)

    if len(all_results) == 0:
        return narrative_text
    if len(all_results) >= 12:
        # Coverage-aware gating: for long narrative text where regex extracted
        # many items but only from part of the document, still trigger LLM to
        # cover the remaining sections.  This prevents the structural flaw
        # where method-3 regex produces hundreds of items from the first half,
        # causing LLM fallback to be permanently unreachable.
        if (
            narrative_text
            and _count_textual_chars(text_content) > _LLM_SEMANTIC_MAX_TEXT_CHARS
        ):
            coverage = _estimate_text_coverage(all_results, text_content)
            if coverage < 0.75:
                logger.info(
                    f"Coverage-aware gate: regex items={len(all_results)} but "
                    f"text coverage={coverage:.0%} < 75% → enabling LLM supplement"
                )
                return True
        return False
    if visual_heavy and len(structured_results) <= 1:
        return False

    strong_items = sum(1 for item in all_results if float(item.get("confidence", 0.0)) >= 0.85)
    weak_items = sum(1 for item in all_results if float(item.get("confidence", 1.0)) < 0.75)
    unique_fields = len({str(item.get("field_name", "")).strip() for item in all_results if str(item.get("field_name", "")).strip()})
    structured_strong = sum(1 for item in structured_results if float(item.get("confidence", 0.0)) >= 0.85)

    if strong_items >= 6 and unique_fields >= 4:
        return False
    if narrative_text:
        if structured_strong >= 6 and unique_fields >= 4:
            return False
        if len(structured_results) >= 8 and weak_items <= max(1, len(all_results) // 5):
            return False
        if len(structured_results) == 0:
            return True
        return weak_items >= max(2, len(all_results) // 3) or unique_fields < 4
    return weak_items >= max(2, len(all_results) // 2) and (len(kv_results) + len(entity_results)) <= 6


class ExtractionService:
    """文档信息提取服务 - 正则优先模式"""

    def extract_document(
        self,
        db: Session,
        document_id: int,
        extract_profile: str = "balanced",
        target_fields: Optional[List[str]] = None,
        template_context: Optional[Dict[str, Any]] = None,
    ) -> List[Dict]:
        """提取单个文档的关键信息（正则为主，极速完成）"""
        doc = db.query(Document).filter(Document.id == document_id).first()
        if not doc:
            raise ValueError(f"文档不存在: {document_id}")

        doc.status = "parsing"
        db.commit()

        try:
            # 解析文档
            import time as _time
            _t0 = _time.time()
            parser = get_parser(doc.file_path)

            # ──────────────────────────────────────────────────────────────
            # 方案 F: Pipeline parallelization for image-heavy documents.
            #
            # For DOCX files, we split parsing into two phases:
            #   Phase 1: Text + native tables only (skip_images=True) → ~0.5s
            #   Phase 2: Full parse with OCR → 90-100s (CPU-bound)
            #
            # During Phase 2, we run LLM semantic extraction on Phase 1
            # text in a background thread (IO-bound). This overlaps the
            # LLM network wait (5-45s) with OCR compute time, effectively
            # removing LLM latency from the critical path.
            # ──────────────────────────────────────────────────────────────
            _pipeline_llm_future = None
            _pipeline_llm_text = None
            normalized_file_type_early = str(doc.file_type or "").lower()
            _is_docx_pipeline = normalized_file_type_early in {"docx", "doc"} and extract_profile != "fast"

            if _is_docx_pipeline:
                # Phase 1: Quick text-only parse (no OCR)
                try:
                    parsed_text_only = parser.parse(doc.file_path, profile=extract_profile, skip_images=True)
                    _pipeline_llm_text = (
                        parsed_text_only.get("full_text")
                        or parsed_text_only.get("text_content")
                        or parsed_text_only.get("content")
                        or ""
                    )
                except (TypeError, Exception) as _skip_exc:
                    logger.debug(f"Pipeline skip_images not supported: {_skip_exc}")
                    _pipeline_llm_text = None

                # Start LLM extraction in background if we have enough text
                if _pipeline_llm_text and len(_pipeline_llm_text) >= 200:
                    from concurrent.futures import ThreadPoolExecutor
                    _pipeline_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="llm_pipeline")

                    def _pipeline_llm_extract(text_content_arg: str, filename_arg: str):
                        """Run LLM semantic extraction in background during OCR."""
                        try:
                            from services.llm_service import llm_service
                            return llm_service.extract_key_info(
                                text_content_arg[:12000],
                                filename_arg,
                                timeout_seconds=30,
                                max_retries=0,
                            )
                        except Exception as exc:
                            logger.debug(f"Pipeline LLM extraction failed (non-critical): {exc}")
                            return []

                    _pipeline_llm_future = _pipeline_executor.submit(
                        _pipeline_llm_extract, _pipeline_llm_text, doc.filename
                    )
                    logger.info(f"Pipeline: LLM extraction started in background for {doc.filename} ({len(_pipeline_llm_text)} chars)")

            # Phase 2: Full parse (with OCR for all images)
            try:
                parsed = parser.parse(doc.file_path, profile=extract_profile)
            except TypeError:
                # Backward compatibility for parsers that do not accept profile.
                parsed = parser.parse(doc.file_path)

            text_content = (
                parsed.get("full_text")
                or parsed.get("text_content")
                or parsed.get("content")
                or ""
            )
            normalized_target_fields = _normalize_target_fields(target_fields)
            normalized_file_type = str(doc.file_type or "").lower()
            is_spreadsheet_doc = normalized_file_type in _SPREADSHEET_FILE_TYPES or str(parsed.get("type", "") or "").lower() in _SPREADSHEET_FILE_TYPES
            spreadsheet_fallback_text = _build_spreadsheet_text_excerpt(parsed, normalized_target_fields) if is_spreadsheet_doc else text_content

            doc.text_content = text_content
            db.commit()

            _parse_dur = _time.time() - _t0
            db.add(OperationLog(
                event_type="parse",
                document_id=document_id,
                document_name=doc.filename,
                detail=f"文档解析完成，文本长度: {len(text_content)} 字",
                result_count=len(text_content),
                duration=round(_parse_dur, 2),
                status="success"
            ))
            db.commit()

            # 初始化进度
            extraction_progress[document_id] = {"current": 0, "total": 3, "status": "extracting"}

            logger.info(f"开始正则提取 {doc.filename}，文本长度: {len(text_content)}")

            structured_results: List[Dict] = []
            llm_semantic_used = False
            llm_added = 0
            template_targeted_results: List[Dict[str, Any]] = []
            spreadsheet_text_fallback_needed = False
            narrative_doc_type = {
                "doc_type": _TXT_DOC_TYPE_UNKNOWN,
                "confidence": 0.0,
                "reason": "",
                "recommended_extract_mode": "template_guided",
                "classifier": "none",
            }
            if doc.file_type.lower() in _IMAGE_FILE_TYPES or parsed.get("type") == "image":
                structured_results = _extract_structured_items_from_image_parse(parsed)
                if structured_results:
                    logger.info(f"图片结构化提取: {len(structured_results)} 条")
            elif is_spreadsheet_doc:
                structured_results = _extract_spreadsheet_structured_items(parsed, normalized_target_fields)
                spreadsheet_text_fallback_needed = _spreadsheet_structured_fallback_needed(
                    structured_results,
                    normalized_target_fields,
                )
                if structured_results:
                    logger.info(f"Spreadsheet structured extraction: {len(structured_results)} items")
                if spreadsheet_text_fallback_needed:
                    db.add(OperationLog(
                        event_type="spreadsheet_text_fallback",
                        document_id=document_id,
                        document_name=doc.filename,
                        detail=f"Structured spreadsheet extraction insufficient; fallback text length={len(spreadsheet_fallback_text)}",
                        result_count=len(structured_results),
                        duration=0,
                        status="warning"
                    ))
                    db.commit()
            else:
                narrative_doc_type = _classify_narrative_doc_type(
                    parsed,
                    doc.file_type,
                    text_content,
                    filename=doc.filename,
                    target_fields=normalized_target_fields,
                )
                if doc.file_type.lower() in _TEXT_FRIENDLY_FILE_TYPES:
                    db.add(OperationLog(
                        event_type="txt_doc_type_classify",
                        document_id=document_id,
                        document_name=doc.filename,
                        detail=(
                            f"doc_type={narrative_doc_type.get('doc_type', _TXT_DOC_TYPE_UNKNOWN)}; "
                            f"classifier={narrative_doc_type.get('classifier', 'none')}; "
                            f"reason={str(narrative_doc_type.get('reason', '') or '')[:160]}"
                        ),
                        result_count=0,
                        duration=0,
                        status="success"
                    ))
                    db.commit()

                structured_results = _extract_narrative_structured_items(
                    parsed,
                    doc.file_type,
                    text_content,
                    doc_type=str(narrative_doc_type.get("doc_type", _TXT_DOC_TYPE_UNKNOWN) or _TXT_DOC_TYPE_UNKNOWN),
                )
                if structured_results:
                    logger.info(f"叙述型结构化提取: {len(structured_results)} 条")

            # 第1步: 正则键值对提取
            extraction_progress[document_id] = {"current": 1, "total": 3, "status": "extracting"}
            _t1 = _time.time()
            kv_results = _extract_by_regex(
                spreadsheet_fallback_text if (is_spreadsheet_doc and spreadsheet_text_fallback_needed) else text_content
            )
            _regex_dur = _time.time() - _t1
            if is_spreadsheet_doc and not spreadsheet_text_fallback_needed:
                kv_results = []
            logger.info(f"正则键值对提取: {len(kv_results)} 条")

            # 第2步: 特定模式实体提取
            extraction_progress[document_id] = {"current": 2, "total": 3, "status": "extracting"}
            entity_results = _extract_entities_by_pattern(
                spreadsheet_fallback_text if (is_spreadsheet_doc and spreadsheet_text_fallback_needed) else text_content
            )
            if is_spreadsheet_doc and not spreadsheet_text_fallback_needed:
                entity_results = []
            if doc.file_type.lower() in _TEXT_FRIENDLY_FILE_TYPES:
                current_doc_type = str(narrative_doc_type.get("doc_type", _TXT_DOC_TYPE_UNKNOWN) or _TXT_DOC_TYPE_UNKNOWN)
                structured_results = _suppress_overbroad_generic_items(
                    structured_results,
                    target_fields=normalized_target_fields,
                    doc_type=current_doc_type,
                )
                kv_results = _suppress_overbroad_generic_items(
                    kv_results,
                    target_fields=normalized_target_fields,
                    doc_type=current_doc_type,
                )
                entity_results = _suppress_overbroad_generic_items(
                    entity_results,
                    target_fields=normalized_target_fields,
                    doc_type=current_doc_type,
                )
            logger.info(f"实体模式提取: {len(entity_results)} 条")

            if normalized_target_fields:
                structured_results, kv_results, entity_results = _narrow_generic_results_to_targets(
                    structured_results,
                    kv_results,
                    entity_results,
                    normalized_target_fields,
                )

            db.add(OperationLog(
                event_type="extract",
                document_id=document_id,
                document_name=doc.filename,
                detail=f"正则提取: {len(kv_results)} 条键值对 + {len(entity_results)} 条实体",
                result_count=len(kv_results) + len(entity_results),
                duration=round(_regex_dur, 2),
                status="success"
            ))
            db.commit()

            # 合并去重
            template_name = ""
            if isinstance(template_context, dict):
                template_name = str(template_context.get("template_filename", "") or "")
            template_target_text = spreadsheet_fallback_text if is_spreadsheet_doc else text_content
            if (
                normalized_target_fields
                and _count_textual_chars(template_target_text) >= 120
                and (not is_spreadsheet_doc or spreadsheet_text_fallback_needed)
            ):
                template_targeted_results = _extract_template_targeted_items(
                    template_target_text,
                    template_name or doc.filename,
                    normalized_target_fields,
                )
                if template_targeted_results:
                    db.add(OperationLog(
                        event_type="template_guided_extract",
                        document_id=document_id,
                        document_name=doc.filename,
                        detail=f"Template-guided extraction matched {len(template_targeted_results)} items from {len(normalized_target_fields)} target fields",
                        result_count=len(template_targeted_results),
                        duration=0,
                        status="success"
                    ))
                    db.commit()

            base_results = _merge_results_with_priority(
                template_targeted_results,
                structured_results + kv_results + entity_results,
            )
            all_results = list(base_results)
            seen = {
                (
                    str(item.get("field_name", "") or "").strip(),
                    str(item.get("field_value", "") or "").strip(),
                )
                for item in all_results
            }

            # ── Collect pipeline LLM results (方案 F) ──
            # These were running in a background thread during OCR.
            # Keep a separate list so results survive all_results rebuilds.
            _pipeline_llm_items: List[Dict[str, Any]] = []
            if _pipeline_llm_future is not None:
                try:
                    _pipeline_llm_results = _pipeline_llm_future.result(timeout=5)
                    _pipeline_added = 0
                    for item in (_pipeline_llm_results or []):
                        key = (
                            str(item.get("field_name", "") or "").strip(),
                            str(item.get("field_value", "") or "").strip(),
                        )
                        if key[0] and key[1] and key not in seen:
                            seen.add(key)
                            item["confidence"] = item.get("confidence", 0.7)
                            if "category" not in item:
                                item["category"] = _categorize_field(item["field_name"])
                            all_results.append(item)
                            _pipeline_llm_items.append(item)
                            _pipeline_added += 1
                    if _pipeline_added > 0:
                        logger.info(f"Pipeline LLM: merged {_pipeline_added} items (ran during OCR)")
                        db.add(OperationLog(
                            event_type="pipeline_llm",
                            document_id=document_id,
                            document_name=doc.filename,
                            detail=f"Pipeline LLM extraction (parallel with OCR): {_pipeline_added} items",
                            result_count=_pipeline_added,
                            duration=0,
                            status="success"
                        ))
                        db.commit()
                except Exception as _pipe_exc:
                    logger.debug(f"Pipeline LLM result collection failed (non-critical): {_pipe_exc}")
                finally:
                    try:
                        _pipeline_executor.shutdown(wait=False)
                    except Exception:
                        pass

            # === 方案A: 合并多轮串行LLM为并行单次通过 ===
            # 第1步: 评估当前覆盖率
            fallback_assessment = _assess_template_guided_fallback_strategy(
                normalized_target_fields,
                template_targeted_results,
                corroboration_results=structured_results + kv_results + entity_results,
            )

            # 第2步: 并行执行 escalated extraction + suspicious verification
            # (原来这两步是串行的，合计~30-60s，现在并行~12-18s)
            _escalated_items: List[Dict[str, Any]] = []
            verified_suspicious_fields: List[str] = []

            _need_escalate = False
            _need_verify = bool(fallback_assessment.get("should_verify_suspicious_fields"))
            _escalate_fields: List[str] = []

            if (
                doc.file_type.lower() in _TEXT_FRIENDLY_FILE_TYPES
                and normalized_target_fields
            ):
                matched_fields = set(fallback_assessment.get("matched_fields", []) or [])
                uncovered_fields = [
                    field for field in normalized_target_fields
                    if field not in matched_fields
                ]
                _need_escalate = bool(
                    uncovered_fields
                    and (
                        float(fallback_assessment.get("coverage", 0.0) or 0.0) < 0.75
                        or bool(fallback_assessment.get("suspicious_fields"))
                    )
                )
                if _need_escalate:
                    _escalate_fields = uncovered_fields[:24]

            if _need_escalate or _need_verify:
                from concurrent.futures import ThreadPoolExecutor as _EscPool, as_completed as _esc_done
                _esc_futures = {}
                _esc_executor = _EscPool(max_workers=2, thread_name_prefix="esc_verify")

                if _need_escalate and _escalate_fields:
                    def _do_escalate():
                        return _extract_template_targeted_items(
                            template_target_text,
                            template_name or doc.filename,
                            _escalate_fields,
                        )
                    _esc_futures["escalate"] = _esc_executor.submit(_do_escalate)

                if _need_verify:
                    _susp_fields = fallback_assessment.get("suspicious_fields", [])
                    def _do_verify():
                        return _verify_suspicious_target_fields(
                            template_target_text,
                            template_name or doc.filename,
                            normalized_target_fields,
                            template_targeted_results,
                            _susp_fields,
                        )
                    _esc_futures["verify"] = _esc_executor.submit(_do_verify)

                for future in _esc_done(_esc_futures.values()):
                    pass  # Wait for all to complete

                # Collect results
                if "escalate" in _esc_futures:
                    try:
                        escalated_targeted_results = _esc_futures["escalate"].result(timeout=1)
                        if escalated_targeted_results:
                            template_targeted_results = _merge_results_with_priority(
                                template_targeted_results,
                                escalated_targeted_results,
                            )
                            _escalated_items = escalated_targeted_results
                            db.add(OperationLog(
                                event_type="template_guided_escalate",
                                document_id=document_id,
                                document_name=doc.filename,
                                detail=(
                                    f"Escalated targeted extraction for {len(_escalate_fields)} uncovered core fields; "
                                    f"matched {len(escalated_targeted_results)} items"
                                ),
                                result_count=len(escalated_targeted_results),
                                duration=0,
                                status="success"
                            ))
                            db.commit()
                    except Exception as _esc_exc:
                        logger.debug(f"Escalated extraction failed (non-critical): {_esc_exc}")

                if "verify" in _esc_futures:
                    try:
                        template_targeted_results, verified_suspicious_fields = _esc_futures["verify"].result(timeout=1)
                        if verified_suspicious_fields:
                            db.add(OperationLog(
                                event_type="template_guided_verify",
                                document_id=document_id,
                                document_name=doc.filename,
                                detail=f"Verified suspicious template fields: {', '.join(verified_suspicious_fields[:8])}",
                                result_count=len(verified_suspicious_fields),
                                duration=0,
                                status="success"
                            ))
                            db.commit()
                    except Exception as _ver_exc:
                        logger.debug(f"Suspicious verification failed (non-critical): {_ver_exc}")

                _esc_executor.shutdown(wait=False)

                # Rebuild all_results after escalate/verify
                base_results = _merge_results_with_priority(
                    template_targeted_results,
                    structured_results + kv_results + entity_results,
                )
                all_results = list(base_results)
                seen = {
                    (
                        str(item.get("field_name", "") or "").strip(),
                        str(item.get("field_value", "") or "").strip(),
                    )
                    for item in all_results
                }
                for _plitem in _pipeline_llm_items:
                    _plkey = (str(_plitem.get("field_name", "") or "").strip(), str(_plitem.get("field_value", "") or "").strip())
                    if _plkey[0] and _plkey[1] and _plkey not in seen:
                        seen.add(_plkey)
                        all_results.append(_plitem)

                # Re-assess after parallel work (single assessment, not two serial ones)
                fallback_assessment = _assess_template_guided_fallback_strategy(
                    normalized_target_fields,
                    template_targeted_results,
                    corroboration_results=structured_results + kv_results + entity_results,
                )

            # 第3步: 决定是否需要 generic LLM fallback
            skip_generic_llm_fallback = bool(fallback_assessment.get("should_skip_generic_fallback")) or bool(
                fallback_assessment.get("should_verify_suspicious_fields")
            )
            if is_spreadsheet_doc and not spreadsheet_text_fallback_needed:
                skip_generic_llm_fallback = True

            # Coverage-aware override: even when template_guided decides to
            # skip LLM, re-enable it for long narrative text where extracted
            # items only cover part of the document.  This prevents the
            # structural flaw where regex produces hundreds of items from the
            # first half but the second half is completely unextracted.
            if (
                skip_generic_llm_fallback
                and not is_spreadsheet_doc
                and _is_narrative_text_document(parsed, doc.file_type, text_content)
                and _count_textual_chars(text_content) > _LLM_SEMANTIC_MAX_TEXT_CHARS
            ):
                _text_cov = _estimate_text_coverage(all_results, text_content)
                if _text_cov < 0.75:
                    logger.info(
                        f"Coverage-aware override: template-guided skip overridden, "
                        f"text coverage={_text_cov:.0%} < 75% for {len(text_content)}-char narrative"
                    )
                    skip_generic_llm_fallback = False

            if skip_generic_llm_fallback:
                suspicious_desc = ""
                if fallback_assessment.get("suspicious_fields"):
                    suspicious_desc = f"; suspicious fields handled: {', '.join(fallback_assessment['suspicious_fields'][:8])}"
                db.add(OperationLog(
                    event_type="template_guided_skip_llm",
                    document_id=document_id,
                    document_name=doc.filename,
                    detail=f"Skipped generic LLM fallback due to stable template coverage ({len(template_targeted_results)} targeted items){suspicious_desc}",
                    result_count=len(template_targeted_results),
                    duration=0,
                    status="success"
                ))
                db.commit()


            if (not skip_generic_llm_fallback) and _should_use_llm_semantic_fallback(
                parsed,
                doc.file_type,
                spreadsheet_fallback_text if is_spreadsheet_doc else text_content,
                structured_results,
                kv_results,
                entity_results,
                base_results,
                extract_profile,
            ):
                logger.info(f"启用 LLM 语义补全，当前已有 {len(all_results)} 条基础结果")
                try:
                    from services.llm_service import llm_service
                    llm_semantic_used = True
                    _llm_source_text = spreadsheet_fallback_text if is_spreadsheet_doc else text_content
                    _llm_input_text = _smart_sample_text(_llm_source_text, _LLM_SEMANTIC_MAX_TEXT_CHARS)

                    # Schema-first (targeted) extraction when template
                    # fields are known — produces higher-quality results
                    # that directly match the template, and is faster
                    # than generic extraction (~8s vs ~28s).
                    # Generic extraction is used only when no template
                    # targets are available (exploratory mode).
                    if normalized_target_fields:
                        llm_results = llm_service.extract_targeted_key_info(
                            normalized_target_fields,
                            _llm_input_text,
                            filename=doc.filename,
                            timeout_seconds=_LLM_SEMANTIC_TIMEOUT_SECONDS,
                        )
                    else:
                        llm_results = llm_service.extract_key_info(
                            _llm_input_text,
                            doc.filename,
                            timeout_seconds=_LLM_SEMANTIC_TIMEOUT_SECONDS,
                            max_retries=0,
                        )
                    max_llm_added = 80 if len(all_results) == 0 else max(20, len(all_results) * 4)
                    for item in llm_results:
                        key = (item.get("field_name", ""), item.get("field_value", ""))
                        if key[0] and key[1] and key not in seen:
                            seen.add(key)
                            item["confidence"] = item.get("confidence", 0.7)
                            if "category" not in item:
                                item["category"] = _categorize_field(item["field_name"])
                            all_results.append(item)
                            llm_added += 1
                            if llm_added >= max_llm_added:
                                break
                    logger.info(f"LLM 兜底补充: {llm_added} 条 ({'targeted' if normalized_target_fields else 'generic'})")
                    if llm_added > 0:
                        db.add(OperationLog(
                            event_type="llm_fallback",
                            document_id=document_id,
                            document_name=doc.filename,
                            detail=f"LLM语义兜底补充({'定向' if normalized_target_fields else '通用'}): {llm_added} 条",
                            result_count=llm_added,
                            duration=0,
                            status="success"
                        ))
                        db.commit()
                except Exception as e:
                    logger.warning(f"LLM 兜底提取失败(不影响正则结果): {e}")
                    db.add(OperationLog(
                        event_type="llm_fallback_failed",
                        document_id=document_id,
                        document_name=doc.filename,
                        detail=f"LLM语义兜底失败: {str(e)[:150]}",
                        result_count=0,
                        duration=0,
                        status="warning"
                    ))
                    db.commit()

            extraction_progress[document_id] = {"current": 3, "total": 3, "status": "extracting"}

            # 存储结果
            db.query(ExtractedData).filter(ExtractedData.document_id == document_id).delete()

            for item in all_results:
                ed = ExtractedData(
                    document_id=document_id,
                    category=item.get("category", "未分类"),
                    field_name=item.get("field_name", ""),
                    field_value=item.get("field_value", ""),
                    confidence=item.get("confidence", 1.0),
                    source_text=item.get("source_text", "")
                )
                db.add(ed)

            doc.status = "extracted"
            db.commit()

            extraction_progress.pop(document_id, None)

            _total_dur = _time.time() - _t0
            try:
                record_ocr_strategy_metric(
                    db=db,
                    document=doc,
                    parsed=parsed,
                    extract_profile=extract_profile,
                    parse_duration=_parse_dur,
                    total_extract_duration=_total_dur,
                    llm_semantic_used=llm_semantic_used,
                    llm_added_count=llm_added,
                )
            except Exception as metric_error:
                logger.warning(f"OCR 策略统计记录失败: {metric_error}")
            db.add(OperationLog(
                event_type="extract_complete",
                document_id=document_id,
                document_name=doc.filename,
                detail=f"提取完成: 共 {len(all_results)} 条数据",
                result_count=len(all_results),
                duration=round(_total_dur, 2),
                status="success"
            ))
            db.commit()

            logger.info(f"文档 {doc.filename} 提取完成，共 {len(all_results)} 条数据")
            return all_results

        except Exception as e:
            doc.status = "error"
            db.commit()
            extraction_progress.pop(document_id, None)
            db.add(OperationLog(
                event_type="extract_error",
                document_id=document_id,
                document_name=doc.filename,
                detail=f"提取失败: {str(e)[:200]}",
                result_count=0,
                duration=0,
                status="error"
            ))
            db.commit()
            logger.error(f"文档 {doc.filename} 提取失败: {e}")
            raise

    def extract_all_documents(self, db: Session, extract_profile: str = "balanced") -> Dict:
        """批量提取所有未提取的文档"""
        docs = (
            db.query(Document)
            .filter(Document.is_current == True, Document.status.in_(["uploaded", "error"]))  # noqa: E712
            .all()
        )
        results = {"success": [], "failed": []}

        for doc in docs:
            try:
                self.extract_document(db, doc.id, extract_profile=extract_profile)
                results["success"].append(doc.filename)
            except Exception as e:
                results["failed"].append({"filename": doc.filename, "error": str(e)})

        return results


extraction_service = ExtractionService()
