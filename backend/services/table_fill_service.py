"""
鐞涖劍鐗搁懛顏勫З婵夘偄鍟撻張宥呭 - 閺€顖涘瘮濡亞澧楅崪宀€鐝悧鍫ｃ€冩径?
閺嶇绺? 閻╁瓨甯存禒搴㈢爱閺傚洦銆傞弬鍥ㄦ拱娑擃叀袙閺嬫劒姹夐崨妯款唶瑜版洩绱濋幐澶婂灙閸氬秵妲х亸鍕煂濡剝婢?
"""
import json
import os
import re
import time
import logging
from copy import copy, deepcopy
from datetime import datetime
from typing import Dict, Any, List, Tuple, Optional, Set
from pathlib import Path
from uuid import uuid4
from sqlalchemy.orm import Session
import openpyxl
from docx import Document as DocxDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from difflib import SequenceMatcher

from database import Document, ExtractedData, OperationLog, TableFillRecord
from parsers import get_parser
from config import (
    OUTPUT_DIR,
    DOCX_HORIZONTAL_AUTO_EXPAND_CELL_BUDGET,
    DOCX_HORIZONTAL_AUTO_EXPAND_HARD_LIMIT,
    DOCX_HORIZONTAL_AUTO_EXPAND_LIMIT,
)
from services.fill_target_service import (
    build_field_alias_candidates,
    build_template_fill_target_model,
    infer_field_value_kind,
    infer_value_unit_kind,
    resolve_canonical_field_families,
    semantic_field_match_score,
    value_compatible_with_field,
)

logger = logging.getLogger(__name__)
_HEADER_CLEAN_RE = re.compile(r'[\s:\uFF1A\?\uFF1F\(\)\uFF08\uFF09,\uFF0C;\uFF1B_\-]+')
_HEADER_SUBSCRIPT_TRANSLATION = str.maketrans(
    {
        "\u2080": "0",
        "\u2081": "1",
        "\u2082": "2",
        "\u2083": "3",
        "\u2084": "4",
        "\u2085": "5",
        "\u2086": "6",
        "\u2087": "7",
        "\u2088": "8",
        "\u2089": "9",
        "\uFF0E": ".",
    }
)
_MISSING_VALUE_TOKENS = {
    "",
    "?",
    "\uFF1F",
    "-",
    "--",
    "---",
    "\u2014",
    "\u2014\u2014",
    "n/a",
    "na",
    "null",
    "none",
    "unknown",
    "unk",
}
_HEADER_ALIAS_GROUPS = {
    "pm10": {"pm10", "pm\u2081\u2080", "pm10\u76d1\u6d4b\u503c", "pm\u2081\u2080\u76d1\u6d4b\u503c"},
    "pm25": {"pm25", "pm2.5", "pm\u2082.\u2085", "pm2.5\u76d1\u6d4b\u503c", "pm\u2082.\u2085\u76d1\u6d4b\u503c", "pm25\u76d1\u6d4b\u503c"},
    "so2": {"so2", "so\u2082", "\u4e8c\u6c27\u5316\u786b", "\u4e8c\u6c27\u5316\u786b\u76d1\u6d4b\u503c"},
    "no2": {"no2", "no\u2082", "\u4e8c\u6c27\u5316\u6c2e", "\u4e8c\u6c27\u5316\u6c2e\u76d1\u6d4b\u503c"},
    "o3": {"o3", "o\u2083", "\u81ed\u6c27", "\u81ed\u6c27\u76d1\u6d4b\u503c"},
    "co": {"co", "\u4e00\u6c27\u5316\u78b3", "\u4e00\u6c27\u5316\u78b3\u76d1\u6d4b\u503c"},
    "order_id": {"\u8ba2\u5355id", "orderid", "\u8ba2\u5355\u7f16\u53f7"},
    "user_id": {"\u7528\u6237id", "userid", "\u5ba2\u6237id"},
    "product_id": {"\u5546\u54c1id", "comid", "productid", "commodityid", "itemid", "skuid"},
    "product_name": {"\u5546\u54c1\u540d\u79f0", "productname", "commodityname", "itemname"},
    "product_category": {"\u5546\u54c1\u7c7b\u522b", "\u5546\u54c1\u5206\u7c7b", "productcategory", "commoditycategory", "category"},
    "quantity": {"\u8d2d\u4e70\u6570\u91cf", "\u6570\u91cf", "\u8d2d\u4e70\u4ef6\u6570", "comnum", "quantity", "qty"},
    "unit_price": {"\u5355\u4ef7", "price", "unitprice"},
    "order_amount": {"\u8ba2\u5355\u91d1\u989d", "\u8ba2\u5355\u603b\u989d", "orderamount", "ordertotal", "amount", "totalamount"},
    "payment_method": {"\u652f\u4ed8\u65b9\u5f0f", "paytype", "paymenttype", "paymentmethod"},
    "order_date": {"\u8ba2\u5355\u65e5\u671f", "orderdate"},
    "ship_date": {"\u53d1\u8d27\u65e5\u671f", "shipdate", "deliverydate", "dispatchdate"},
    "receive_date": {"\u6536\u8d27\u65e5\u671f", "receivedate", "arrivaldate"},
    "tracking_no": {"\u7269\u6d41\u5355\u53f7", "trackingno", "trackingnumber", "logisticsno", "waybillno"},
    "shipping_address": {"\u6536\u8d27\u5730\u5740", "\u5730\u5740", "shippingaddress", "receiveraddress"},
    "contact_phone": {"\u8054\u7cfb\u7535\u8bdd", "\u624b\u673a\u53f7", "phone", "mobile", "contactphone"},
    "order_status": {"\u8ba2\u5355\u72b6\u6001", "orderstatus", "status"},
    "payment_status": {"\u652f\u4ed8\u72b6\u6001", "paystatus", "paymentstatus"},
    "discount_amount": {"\u4f18\u60e0\u91d1\u989d", "discountamount", "discount", "spediscount", "couponamount"},
    "actual_amount": {"\u5b9e\u4ed8\u91d1\u989d", "paidamount", "actualamount", "netamount"},
    "remarks": {"\u5907\u6ce8", "remark", "remarks", "note"},
    "return_policy": {"\u9000\u8d27\u653f\u7b56", "\u9000\u6362\u8d27\u653f\u7b56", "retpolicy", "returnpolicy", "refundpolicy"},
    "after_sale": {"\u552e\u540e\u670d\u52a1", "\u552e\u540e", "aftsale", "aftersale", "aftersalesservice", "aftersaleservice"},
    "customer_evaluation": {"\u5ba2\u6237\u8bc4\u4ef7", "\u7528\u6237\u8bc4\u4ef7", "\u8bc4\u4ef7", "cusevalu", "customerevaluation", "customerreview", "review", "rating"},
    "special_needs": {"\u7279\u6b8a\u9700\u6c42", "\u7279\u6b8a\u8981\u6c42", "speneed", "specialneed", "specialneeds", "specialrequirement"},
    "delivery_type": {"\u914d\u9001\u65b9\u5f0f", "\u7269\u6d41\u65b9\u5f0f", "\u5feb\u9012\u65b9\u5f0f", "deltype", "deliverytype", "deliverymethod", "shippingmethod", "shippingtype"},
    "order_time": {"\u8ba2\u5355\u65f6\u95f4", "\u4e0b\u5355\u65f6\u95f4", "ordertime"},
    "order_origin": {"\u8ba2\u5355\u6765\u6e90", "\u6e20\u9053\u6765\u6e90", "\u6765\u6e90\u6e20\u9053", "orderorigin", "ordersource", "saleschannel", "channel"},
    "promotion": {"\u4fc3\u9500\u6d3b\u52a8", "\u4fc3\u9500\u4fe1\u606f", "\u4fc3\u9500", "promition", "promotion", "promo", "campaign"},
    "order_handler": {"\u7ecf\u529e\u4eba", "\u64cd\u4f5c\u4eba", "\u5904\u7406\u4eba", "orderhand", "orderhandler", "handler", "operator"},
    "sales_department": {"\u9500\u552e\u90e8\u95e8", "\u90e8\u95e8", "saledep", "salesdep", "salesdepartment", "department", "dept"},
}
_CITY_NAME_LEXICON = (
    "\u5317\u4eac", "\u4e0a\u6d77", "\u5e7f\u5dde", "\u6df1\u5733", "\u676d\u5dde", "\u6210\u90fd", "\u5357\u4eac", "\u6b66\u6c49", "\u82cf\u5dde", "\u91cd\u5e86", "\u5929\u6d25", "\u957f\u6c99", "\u9752\u5c9b",
    "\u5b81\u6ce2", "\u65e0\u9521", "\u897f\u5b89", "\u90d1\u5dde", "\u5408\u80a5", "\u53a6\u95e8", "\u4e1c\u839e", "\u6d4e\u5357", "\u798f\u5dde", "\u4f5b\u5c71", "\u6606\u660e", "\u5927\u8fde", "\u6c88\u9633", "\u5e38\u5dde",
    "\u54c8\u5c14\u6ee8", "\u5357\u660c", "\u6cc9\u5dde", "\u5357\u901a", "\u70df\u53f0", "\u6e29\u5dde", "\u8d35\u9633", "\u5357\u5b81", "\u77f3\u5bb6\u5e84", "\u957f\u6625", "\u73e0\u6d77", "\u592a\u539f",
    "\u7ecd\u5174", "\u91d1\u534e", "\u5609\u5174", "\u5f90\u5dde", "\u60e0\u5dde", "\u53f0\u5dde", "\u626c\u5dde", "\u4e2d\u5c71", "\u5170\u5dde", "\u4e4c\u9c81\u6728\u9f50", "\u547c\u548c\u6d69\u7279", "\u6d1b\u9633", "\u5510\u5c71", "\u6e56\u5dde", "\u6d77\u53e3", "\u6f4d\u574a",
    "\u6cf0\u5dde", "\u9547\u6c5f", "\u76d0\u57ce", "\u829c\u6e56", "\u5b9c\u660c", "\u6f33\u5dde", "\u8fde\u4e91\u6e2f", "\u6dee\u5b89", "\u94f6\u5ddd", "\u6c5f\u95e8", "\u6d4e\u5b81", "\u6dc4\u535a", "\u8944\u9633", "\u7ef5\u9633", "\u9075\u4e49", "\u6c55\u5934",
    "\u8d63\u5dde", "\u4e34\u6c82", "\u4fdd\u5b9a", "\u5bbf\u8fc1", "\u5b81\u5fb7", "\u5a01\u6d77", "\u4e5d\u6c5f", "\u5eca\u574a", "\u6ca7\u5dde", "\u5357\u9633", "\u6842\u6797", "\u6e5b\u6c5f", "\u5b9c\u5bbe", "\u9f99\u5ca9", "\u8087\u5e86", "\u5cb3\u9633",
    "\u8bb8\u660c", "\u8861\u9633", "\u65b0\u4e61", "\u6ec1\u5dde", "\u54b8\u9633", "\u8386\u7530", "\u5e38\u5fb7", "\u4e0a\u9976", "\u961c\u9633",
)
_CITY_NAME_SORTED = sorted(set(_CITY_NAME_LEXICON), key=len, reverse=True)
_CITY_OCR_ALIAS_MAP = {
    "\u5a01\u9633": "\u54b8\u9633",
}
_VISUAL_FILE_TYPES = {"png", "jpg", "jpeg", "bmp", "tiff", "tif", "webp"}
_TEXT_FRIENDLY_TYPES = {"txt", "md"}
_NARRATIVE_FILE_TYPES = {"docx", "doc", "pdf", "txt", "md"}
_LLM_GAP_FILL_TOTAL_BUDGET_SECONDS = 8.0
_LLM_GAP_FILL_CALL_TIMEOUT_SECONDS = 5.0
_LLM_GAP_FILL_MIN_REMAINING_SECONDS = 0.75
_LLM_GAP_FILL_MAX_HORIZONTAL_TARGETS = 12
_LLM_GAP_FILL_MAX_VERTICAL_FIELDS = 6
_LLM_HEADER_CANONICALIZATION_CALL_TIMEOUT_SECONDS = 4.0
_LLM_HEADER_CANONICALIZATION_MAX_UNMATCHED_COLUMNS = 8
_LLM_HEADER_CANONICALIZATION_MIN_COVERAGE = 0.60
_LLM_HEADER_CANONICALIZATION_SKIP_COVERAGE = 0.85
_SCHEMA_ALIGNMENT_FAILURE_MISSING_RATIO = 0.40
_LLM_GAP_FILL_MAX_COLUMNS = 6
_LLM_HIGH_RISK_VERIFY_TOTAL_BUDGET_SECONDS = 4.0
_LLM_HIGH_RISK_VERIFY_MAX_TARGETS = 4
_LLM_GROUPED_REGROUP_CALL_TIMEOUT_SECONDS = 6.0
_DOCX_BULK_WRITE_CELL_THRESHOLD = 4000
_VERTICAL_LOW_COVERAGE_THRESHOLD = 0.18
_VERTICAL_LOW_COVERAGE_MIN_FIELDS = 8
_GROUPED_HEADER_FAMILY_TOKENS = (
    ("\u65b0\u4e00\u7ebf", "new_tier1"),
    ("\u51c6\u4e00\u7ebf", "quasi_tier1"),
    ("\u4e00\u7ebf", "tier1"),
    ("\u4e8c\u7ebf", "tier2"),
    ("\u4e09\u7ebf", "tier3"),
    ("\u56db\u7ebf", "tier4"),
    ("\u4e94\u7ebf", "tier5"),
    ("\u516d\u7ebf", "tier6"),
)
_GROUPED_HEADER_FAMILY_ORDER = {family: idx for idx, (_token, family) in enumerate(_GROUPED_HEADER_FAMILY_TOKENS)}
_DOCUMENT_PARSING_TIMEOUT_SECONDS = 15 * 60
_TABLE_FILL_TIMEOUT_SECONDS = 15 * 60

def _replace_xml_properties(target_element, attr_name: str, source_properties) -> None:
    current = getattr(target_element, attr_name, None)
    if current is not None:
        target_element.remove(current)
    if source_properties is not None:
        target_element.insert(0, deepcopy(source_properties))


def _clone_openpyxl_row_style(ws, source_row: int, target_row: int, max_col: int) -> None:
    if source_row <= 0 or target_row <= 0 or source_row == target_row:
        return

    source_dim = ws.row_dimensions[source_row]
    target_dim = ws.row_dimensions[target_row]
    target_dim.height = source_dim.height
    target_dim.hidden = source_dim.hidden
    target_dim.outlineLevel = getattr(source_dim, "outlineLevel", 0)
    if hasattr(target_dim, "outline_level"):
        target_dim.outline_level = getattr(source_dim, "outline_level", 0)
    target_dim.collapsed = source_dim.collapsed

    for col_idx in range(1, max_col + 1):
        source_cell = ws.cell(row=source_row, column=col_idx)
        target_cell = ws.cell(row=target_row, column=col_idx)
        if source_cell.has_style:
            target_cell._style = copy(source_cell._style)
        target_cell.font = copy(source_cell.font)
        target_cell.fill = copy(source_cell.fill)
        target_cell.border = copy(source_cell.border)
        target_cell.alignment = copy(source_cell.alignment)
        target_cell.number_format = copy(source_cell.number_format)
        target_cell.protection = copy(source_cell.protection)


def _clear_docx_paragraph_content(paragraph) -> None:
    p_element = paragraph._p
    p_properties = p_element.pPr
    for child in list(p_element):
        if p_properties is not None and child is p_properties:
            continue
        p_element.remove(child)


def _copy_docx_run_style(source_run, target_run) -> None:
    source_rpr = source_run._r.rPr
    if source_rpr is not None:
        _replace_xml_properties(target_run._r, "rPr", source_rpr)
    if source_run.style is not None:
        target_run.style = source_run.style


def _copy_docx_paragraph_style(source_paragraph, target_paragraph) -> None:
    source_ppr = source_paragraph._p.pPr
    if source_ppr is not None:
        _replace_xml_properties(target_paragraph._p, "pPr", source_ppr)
    if source_paragraph.style is not None:
        target_paragraph.style = source_paragraph.style
    target_paragraph.alignment = source_paragraph.alignment


def _set_docx_cell_text_preserving_style(cell, value: str) -> None:
    value = str(value or "")
    while len(cell.paragraphs) > 1:
        cell._tc.remove(cell.paragraphs[-1]._p)

    paragraph = cell.paragraphs[0] if cell.paragraphs else cell.add_paragraph()
    source_run = paragraph.runs[0] if paragraph.runs else None
    _clear_docx_paragraph_content(paragraph)
    if value:
        run = paragraph.add_run(value)
        if source_run is not None:
            _copy_docx_run_style(source_run, run)


def _copy_docx_row_style(source_row, target_row) -> None:
    source_trpr = source_row._tr.trPr
    if source_trpr is not None:
        _replace_xml_properties(target_row._tr, "trPr", source_trpr)
    target_row.height = source_row.height
    target_row.height_rule = source_row.height_rule

    for source_cell, target_cell in zip(source_row.cells, target_row.cells):
        source_tcpr = source_cell._tc.tcPr
        if source_tcpr is not None:
            _replace_xml_properties(target_cell._tc, "tcPr", source_tcpr)
        target_cell.vertical_alignment = source_cell.vertical_alignment
        if source_cell.paragraphs and target_cell.paragraphs:
            source_paragraph = source_cell.paragraphs[0]
            target_paragraph = target_cell.paragraphs[0]
            _copy_docx_paragraph_style(source_paragraph, target_paragraph)
            if source_paragraph.runs:
                if target_paragraph.runs:
                    _copy_docx_run_style(source_paragraph.runs[0], target_paragraph.runs[0])
                else:
                    placeholder_run = target_paragraph.add_run("")
                    _copy_docx_run_style(source_paragraph.runs[0], placeholder_run)


def _clone_docx_table_row(table, source_row):
    new_tr = deepcopy(source_row._tr)
    table._tbl.append(new_tr)
    return table._tbl.tr_lst[-1]


def _set_docx_tc_text_fast(tc, value: str) -> None:
    text = str(value or "")
    text_nodes = list(tc.iter(qn("w:t")))
    if text_nodes:
        text_nodes[0].text = text
        for node in text_nodes[1:]:
            node.text = ""
        return

    paragraph = tc.find(qn("w:p"))
    if paragraph is None:
        paragraph = OxmlElement("w:p")
        tc.append(paragraph)
    run = OxmlElement("w:r")
    text_node = OxmlElement("w:t")
    text_node.text = text
    run.append(text_node)
    paragraph.append(run)


def _set_docx_cell_text_fast(cell, value: str) -> None:
    _set_docx_tc_text_fast(cell._tc, value)


# ============================================================
# 瀹搞儱鍙块崙鑺ユ殶
# ============================================================

def _similarity(a: str, b: str) -> float:
    """Compute header similarity score."""
    if not a or not b:
        return 0.0

    # Keep digits to distinguish PM10 / PM2.5 style headers.
    a_clean = _normalize_header(str(a))
    b_clean = _normalize_header(str(b))
    if not a_clean or not b_clean:
        return 0.0
    if a_clean == b_clean:
        return 1.0
    if a_clean in b_clean or b_clean in a_clean:
        return 0.85
    return SequenceMatcher(None, a_clean, b_clean).ratio()


def _normalize_header(text: str) -> str:
    normalized = str(text or "").strip().translate(_HEADER_SUBSCRIPT_TRANSLATION).lower()
    normalized = normalized.replace("\uFF08", "(").replace("\uFF09", ")")
    normalized = normalized.replace("pm2.5", "pm25")
    normalized = normalized.replace("pm\u2082.\u2085", "pm25")
    normalized = normalized.replace("o\u2083", "o3").replace("so\u2082", "so2").replace("no\u2082", "no2")
    normalized = _HEADER_CLEAN_RE.sub('', normalized)
    normalized = normalized.replace("\u76d1\u6d4b\u503c", "")
    return normalized


def _header_alias_canonicals(raw_header: str) -> set[str]:
    normalized = _normalize_header(raw_header)
    if not normalized:
        return set()

    matches: set[str] = set()
    for canonical, aliases in _HEADER_ALIAS_GROUPS.items():
        alias_norms = {_normalize_header(alias) for alias in aliases}
        if normalized == canonical or normalized in alias_norms:
            matches.add(canonical)
    matches.update(resolve_canonical_field_families(raw_header))
    return matches


def _header_script_kind(header: str) -> str:
    raw = str(header or "")
    if not raw.strip():
        return "other"
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", raw))
    has_latin = bool(re.search(r"[A-Za-z]", raw))
    if has_cjk and not has_latin:
        return "cjk"
    if has_latin and not has_cjk:
        return "latin"
    if has_cjk and has_latin:
        return "mixed"
    return "other"


def _looks_cross_lingual_header_scene(source_headers: List[str], template_headers: List[str]) -> bool:
    source_kinds = [_header_script_kind(header) for header in source_headers if str(header or "").strip()]
    template_kinds = [_header_script_kind(header) for header in template_headers if str(header or "").strip()]
    if not source_kinds or not template_kinds:
        return False

    source_cjk = sum(1 for kind in source_kinds if kind == "cjk")
    source_latin = sum(1 for kind in source_kinds if kind == "latin")
    template_cjk = sum(1 for kind in template_kinds if kind == "cjk")
    template_latin = sum(1 for kind in template_kinds if kind == "latin")

    source_major = "cjk" if source_cjk >= source_latin else "latin"
    template_major = "cjk" if template_cjk >= template_latin else "latin"
    if source_major == template_major:
        return False

    source_families = set()
    template_families = set()
    for header in source_headers:
        source_families.update(resolve_canonical_field_families(header))
    for header in template_headers:
        template_families.update(resolve_canonical_field_families(header))
    return bool(source_families and template_families)


def _is_identifier_like_header(header: str) -> bool:
    h_norm = _normalize_header(header)
    return h_norm in {"序号", "编号", "序", "#", "no"} or h_norm.startswith("序号") or h_norm.startswith("编号")


def _is_high_risk_fill_field(header: str) -> bool:
    h_norm = _normalize_header(header)
    if not h_norm:
        return False
    high_risk_tokens = (
        "鏃ユ湡",
        "鏃堕棿",
        "閲戦",
        "浠锋牸",
        "鍗曚环",
        "鎬婚",
        "浠樻",
        "鏀粯",
        "rate",
        "ratio",
        "percent",
        "percentage",
        "amount",
        "price",
        "value",
        "date",
        "aqi",
        "gdp",
        "优良率",
        "鍗犳瘮",
        "姣旂巼",
        "姣斾緥",
        "鎸囨暟",
        "增长",
        "鍚屾瘮",
        "鐜瘮",
        "pm10",
        "pm25",
        "so2",
        "no2",
        "o3",
        "co",
    )
    return any(token in h_norm for token in high_risk_tokens)


def _count_fillable_template_columns(template_headers: List[str]) -> int:
    return sum(
        1
        for header in template_headers
        if str(header or "").strip() and not _is_identifier_like_header(str(header or ""))
    )


def _get_sheet_fill_targets(sheet: Dict[str, Any]) -> Dict[str, Any]:
    core_fields = [str(field or "").strip() for field in (sheet.get("core_fields") or []) if str(field or "").strip()]
    optional_fields = [str(field or "").strip() for field in (sheet.get("optional_fields") or []) if str(field or "").strip()]
    orientation = str(sheet.get("orientation", "horizontal") or "horizontal").lower()
    required = bool(sheet.get("required", True))
    required_ambiguous = bool(sheet.get("required_ambiguous", False))
    required_score = float(sheet.get("required_score", 1.0) or 1.0)

    if not core_fields:
        headers = sheet.get("headers", []) or []
        for header in headers:
            name = str(header.get("name", "") if isinstance(header, dict) else header or "").strip()
            if not name or _is_identifier_like_header(name):
                continue
            if any(token in name for token in ("备注", "说明", "注")):
                optional_fields.append(name)
                continue
            core_fields.append(name)

    deduped_core: List[str] = []
    deduped_optional: List[str] = []
    seen = set()
    for field in core_fields:
        key = _normalize_header(field)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped_core.append(field)
    for field in optional_fields:
        key = _normalize_header(field)
        if not key or key in seen:
            continue
        seen.add(key)
        deduped_optional.append(field)

    return {
        "orientation": orientation,
        "core_fields": deduped_core,
        "optional_fields": deduped_optional,
        "required": required,
        "required_ambiguous": required_ambiguous,
        "required_score": required_score,
    }


def _semantic_template_field_score(target_field: str, candidate_field: str, candidate_value: str = "") -> float:
    semantic_score = semantic_field_match_score(target_field, candidate_field, candidate_value)
    lexical_score = _similarity(target_field, candidate_field)
    return max(semantic_score, lexical_score * 0.75)


def _resolve_sheet_required_for_docs(db: Session, sheet: Dict[str, Any], doc_ids: list = None) -> Tuple[bool, Optional[str]]:
    fill_targets = _get_sheet_fill_targets(sheet)
    required = bool(fill_targets.get("required", True))
    if not fill_targets.get("required_ambiguous"):
        return required, None
    if not _docs_are_text_friendly_only(db, doc_ids):
        return required, None

    try:
        from services.llm_service import llm_service

        result = llm_service.classify_template_section_role(
            sheet_name=str(sheet.get("name", "") or sheet.get("sheet_name", "") or ""),
            orientation=str(fill_targets.get("orientation", "horizontal") or "horizontal"),
            core_fields=list(fill_targets.get("core_fields", []) or [])[:12],
            optional_fields=list(fill_targets.get("optional_fields", []) or [])[:12],
            timeout_seconds=3.0,
        )
        confidence = float(result.get("confidence", 0.0) or 0.0)
        if confidence >= 0.6:
            return bool(result.get("required", required)), str(result.get("reason", "") or "").strip() or None
    except Exception:
        pass
    return required, None


def _build_core_header_indices(template_headers: List[str], core_fields: Optional[List[str]] = None) -> List[int]:
    normalized_core = {_normalize_header(field) for field in (core_fields or []) if str(field or "").strip()}
    if not normalized_core:
        return [
            idx
            for idx, header in enumerate(template_headers)
            if str(header or "").strip()
            and not _is_identifier_like_header(str(header or ""))
            and not any(token in str(header or "") for token in ("备注", "说明", "注"))
        ]

    indices: List[int] = []
    for idx, header in enumerate(template_headers):
        header_text = str(header or "").strip()
        if not header_text or _is_identifier_like_header(header_text):
            continue
        if _normalize_header(header_text) in normalized_core:
            indices.append(idx)
    return indices


def _looks_like_title_fragment(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if len(text) >= 18 and any(token in text for token in ("公报", "报告", "分析", "中华人民共和国", "第一部分", "第二部分", "第三部分")):
        return True
    if len(text) >= 28 and re.search(r"[锛屻€傦紱;]", text):
        return True
    return False


def _value_kind_matches_header(header: str, value: str) -> bool:
    if not value:
        return False
    expected_kind = infer_field_value_kind(header)
    if expected_kind in {"generic", "location"}:
        return not _looks_like_title_fragment(value)
    return value_compatible_with_field(header, value)


def _assess_text_fill_quality(
    filled_rows: List[Dict[str, Any]],
    template_headers: List[str],
    core_fields: Optional[List[str]] = None,
) -> Dict[str, Any]:
    core_indices = _build_core_header_indices(template_headers, core_fields)
    if not filled_rows or not core_indices:
        return {
            "core_column_count": len(core_indices),
            "covered_core_columns": 0,
            "core_coverage_ratio": 0.0,
            "dense_row_ratio": 0.0,
            "fragment_row_ratio": 1.0 if filled_rows else 0.0,
            "record_consistency_ratio": 0.0,
            "title_fragment_ratio": 0.0,
        }

    covered_core = set()
    dense_rows = 0
    fragment_rows = 0
    consistent_rows = 0
    title_like_rows = 0
    for row in filled_rows:
        cells = row.get("cells", {}) or {}
        nonempty_core = 0
        valid_value_count = 0
        typed_match_count = 0
        title_like_values = 0
        for idx in core_indices:
            value = _clean_value(cells.get(str(idx), ""))
            if not value:
                continue
            nonempty_core += 1
            covered_core.add(idx)
            if len(value) <= 24 and not re.search(r"[锛屻€傦紱;]{2,}", value):
                valid_value_count += 1
            if _value_kind_matches_header(template_headers[idx], value):
                typed_match_count += 1
            if _looks_like_title_fragment(value):
                title_like_values += 1
        if nonempty_core >= max(1, min(2, len(core_indices))):
            dense_rows += 1
        if nonempty_core and valid_value_count == 0:
            fragment_rows += 1
        if nonempty_core and typed_match_count / max(nonempty_core, 1) >= 0.6:
            consistent_rows += 1
        if nonempty_core and title_like_values / max(nonempty_core, 1) >= 0.5:
            title_like_rows += 1

    row_count = max(len(filled_rows), 1)
    return {
        "core_column_count": len(core_indices),
        "covered_core_columns": len(covered_core),
        "core_coverage_ratio": len(covered_core) / max(len(core_indices), 1),
        "dense_row_ratio": dense_rows / row_count,
        "fragment_row_ratio": fragment_rows / row_count,
        "record_consistency_ratio": consistent_rows / row_count,
        "title_fragment_ratio": title_like_rows / row_count,
    }


def _recover_stale_processing_states(db: Session) -> None:
    now = datetime.utcnow()
    changed = False

    stale_docs = (
        db.query(Document)
        .filter(Document.status == "parsing", Document.is_current == True)  # noqa: E712
        .all()
    )
    for doc in stale_docs:
        updated_at = doc.updated_at or doc.created_at
        if not updated_at:
            continue
        if (now - updated_at).total_seconds() < _DOCUMENT_PARSING_TIMEOUT_SECONDS:
            continue
        doc.status = "error"
        db.add(
            OperationLog(
                event_type="extract_timeout",
                document_id=doc.id,
                document_name=doc.filename,
                detail="瑙ｆ瀽瓒呮椂锛屽凡鑷姩缁撴潫锛岃閲嶈瘯",
                result_count=0,
                duration=0.0,
                status="error",
            )
        )
        changed = True

    stale_records = (
        db.query(TableFillRecord)
        .filter(TableFillRecord.status.in_(["pending", "filling"]))
        .all()
    )
    for record in stale_records:
        created_at = record.created_at
        if not created_at:
            continue
        if (now - created_at).total_seconds() < _TABLE_FILL_TIMEOUT_SECONDS:
            continue
        record.status = "error"
        record.error_stage = record.error_stage or "timeout"
        record.error_message = record.error_message or "澶勭悊瓒呮椂锛屽凡鑷姩缁撴潫锛岃閲嶈瘯"
        if not record.coverage_summary:
            record.coverage_summary = {}
        changed = True

    if changed:
        db.commit()


def _is_label_like_header(header: str) -> bool:
    h_norm = _normalize_header(header)
    if not h_norm:
        return False
    label_tokens = (
        "\u57ce\u5e02",
        "\u5730\u533a",
        "\u533a\u57df",
        "\u540d\u79f0",
        "\u7c7b\u522b",
        "\u9879\u76ee",
        "\u6307\u6807",
        "\u7ad9\u70b9",
        "\u57ce\u533a",
        "\u533a\u53bf",
        "city",
        "region",
        "area",
        "name",
        "label",
        "category",
        "item",
        "site",
    )
    return any(token in h_norm for token in label_tokens)


def _looks_like_image_derived_text(text: str) -> bool:
    raw = str(text or "")
    if not raw.strip():
        return False

    marker_hits = sum(
        raw.count(marker)
        for marker in (
            "[\u56fe\u7247",
            "[\u56fe\u50cf",
            "\u56fe\u7247\u8868\u683c",
            "\u7c7b\u578b: chart",
            "\u7c7b\u578b: table",
            "\u7c7b\u578b: grouped",
        )
    )
    if marker_hits >= 2:
        return True

    if marker_hits == 0:
        return False

    short_lines = sum(1 for line in raw.splitlines() if 0 < len(line.strip()) <= 20)
    sentence_count = sum(raw.count(ch) for ch in ("\u3002", "\uff01", "\uff1f", ".", "!", "?"))
    pipe_count = raw.count("|")
    return len(raw) <= 2000 and (pipe_count >= 4 or short_lines >= 10 or sentence_count <= 4)


def _rule_based_column_mapping(
    source_headers: List[str],
    template_headers: List[str],
    include_fuzzy: bool = True,
) -> Dict[int, int]:
    """Find best source->template column mapping using deterministic rules."""
    mapping: Dict[int, int] = {}
    used_src = set()
    used_tmpl = set()

    # Pass 1: exact / strong keyword matches.
    for ti, th in enumerate(template_headers):
        th_raw = str(th or "")
        th_norm = _normalize_header(th_raw)
        if not th_norm:
            continue

        best_si = -1
        best_rank = -1
        for si, sh in enumerate(source_headers):
            if si in used_src:
                continue

            sh_raw = str(sh or "")
            sh_norm = _normalize_header(sh_raw)
            if not sh_norm:
                continue

            rank = -1
            th_kws = set(_build_header_keywords(th_raw))
            sh_kws = set(_build_header_keywords(sh_raw))
            th_aliases = _header_alias_canonicals(th_raw)
            sh_aliases = _header_alias_canonicals(sh_raw)
            if th_aliases and sh_aliases and th_aliases.intersection(sh_aliases):
                rank = 4
            elif sh_norm == th_norm:
                rank = 4
            elif ("pm10" in th_norm and "pm10" in sh_norm) or (
                ("pm25" in th_norm)
                and ("pm25" in sh_norm)
            ):
                rank = 3
            elif _is_label_like_header(sh_raw) and _is_label_like_header(th_raw):
                rank = 3
            elif th_kws and sh_kws and th_kws.intersection(sh_kws):
                rank = 3
            elif th_norm in sh_norm and len(th_norm) >= 3:
                rank = 2

            if rank > best_rank:
                best_rank = rank
                best_si = si
                if rank == 4:
                    break

        if best_si >= 0 and best_rank >= 2:
            mapping[best_si] = ti
            used_src.add(best_si)
            used_tmpl.add(ti)

    if not include_fuzzy:
        return mapping

    # Pass 2: fuzzy fallback for remaining columns.
    for si, sh in enumerate(source_headers):
        if si in used_src or not str(sh).strip():
            continue

        best_score, best_ti = 0.0, -1
        for ti, th in enumerate(template_headers):
            if ti in used_tmpl or not str(th).strip():
                continue
            score = _similarity(str(sh), str(th))
            th_kws = set(_build_header_keywords(str(th)))
            sh_kws = set(_build_header_keywords(str(sh)))
            th_aliases = _header_alias_canonicals(str(th))
            sh_aliases = _header_alias_canonicals(str(sh))
            if th_aliases and sh_aliases and th_aliases.intersection(sh_aliases):
                score = max(score, 0.95)
            if th_kws and sh_kws and th_kws.intersection(sh_kws):
                score = max(score, 0.82)
            if score > best_score:
                best_score = score
                best_ti = ti

        if best_ti >= 0 and best_score >= 0.55:
            mapping[si] = best_ti
            used_src.add(si)
            used_tmpl.add(best_ti)

    return mapping


def _build_llm_header_examples(
    source_headers: List[str],
    source_rows: Optional[List[List[Any]]],
    source_index: int,
    max_examples: int = 3,
) -> List[str]:
    examples: List[str] = []
    if not source_rows:
        return examples

    for row in source_rows:
        if source_index >= len(row):
            continue
        value = _clean_value(row[source_index])
        if not value or value in examples:
            continue
        examples.append(value)
        if len(examples) >= max_examples:
            break
    return examples


def _should_try_llm_header_canonicalization(
    source_headers: List[str],
    template_headers: List[str],
    base_mapping: Dict[int, int],
) -> bool:
    template_count = sum(1 for header in template_headers if str(header or "").strip())
    if template_count == 0 or template_count > 30:
        return False

    matched = len(base_mapping)
    coverage = matched / max(1, template_count)
    cross_lingual_scene = _looks_cross_lingual_header_scene(source_headers, template_headers)
    if coverage < _LLM_HEADER_CANONICALIZATION_MIN_COVERAGE:
        if not cross_lingual_scene or coverage < 0.34 or matched < 2:
            return False
    if coverage >= _LLM_HEADER_CANONICALIZATION_SKIP_COVERAGE:
        return False

    unmatched_source = [
        idx for idx, header in enumerate(source_headers)
        if idx not in base_mapping and str(header or "").strip()
    ]
    unmatched_template = [
        idx for idx, header in enumerate(template_headers)
        if idx not in set(base_mapping.values()) and str(header or "").strip()
    ]
    if not unmatched_source or not unmatched_template:
        return False
    max_unmatched = _LLM_HEADER_CANONICALIZATION_MAX_UNMATCHED_COLUMNS + (2 if cross_lingual_scene else 0)
    if len(unmatched_source) > max_unmatched:
        return False
    if len(unmatched_template) > max_unmatched:
        return False
    return True


def _canonicalize_headers_with_llm(
    source_headers: List[str],
    template_headers: List[str],
    source_rows: Optional[List[List[Any]]],
    base_mapping: Dict[int, int],
) -> List[str]:
    if not _should_try_llm_header_canonicalization(source_headers, template_headers, base_mapping):
        return list(source_headers)

    from services.llm_service import llm_service

    unmatched_source = [
        idx for idx, header in enumerate(source_headers)
        if idx not in base_mapping and str(header or "").strip()
    ]
    unmatched_template_indices = [
        idx for idx, header in enumerate(template_headers)
        if idx not in set(base_mapping.values()) and str(header or "").strip()
    ]
    unmatched_template_headers = [str(template_headers[idx] or "").strip() for idx in unmatched_template_indices]
    source_payload = []
    for source_index in unmatched_source:
        source_payload.append(
            {
                "source_index": source_index,
                "source_header": str(source_headers[source_index] or "").strip(),
                "sample_values": _build_llm_header_examples(source_headers, source_rows, source_index),
            }
        )

    llm_mappings = llm_service.canonicalize_headers(
        source_payload,
        unmatched_template_headers,
        timeout_seconds=_LLM_HEADER_CANONICALIZATION_CALL_TIMEOUT_SECONDS,
    )
    if not llm_mappings:
        return list(source_headers)

    template_by_normalized = {
        _normalize_header(header): header
        for header in unmatched_template_headers
        if _normalize_header(header)
    }
    canonicalized_headers = list(source_headers)
    for item in llm_mappings:
        source_index = item.get("source_index")
        template_header = str(item.get("template_header", "") or "").strip()
        confidence = float(item.get("confidence", 0.0) or 0.0)
        if source_index not in unmatched_source or confidence < 0.75 or not template_header:
            continue
        resolved_header = template_by_normalized.get(_normalize_header(template_header), "")
        if not resolved_header:
            continue
        canonicalized_headers[source_index] = resolved_header

    return canonicalized_headers


def _find_best_column_mapping(
    source_headers: List[str],
    template_headers: List[str],
    source_rows: Optional[List[List[Any]]] = None,
    header_match_mode: str = "expanded",
) -> Dict[int, int]:
    """Find best source->template column mapping."""
    if str(header_match_mode or "expanded").lower() != "expanded":
        return _rule_based_column_mapping(source_headers, template_headers, include_fuzzy=False)

    base_mapping = _rule_based_column_mapping(source_headers, template_headers)
    canonicalized_headers = _canonicalize_headers_with_llm(
        source_headers,
        template_headers,
        source_rows,
        base_mapping,
    )
    if canonicalized_headers == list(source_headers):
        return base_mapping

    upgraded_mapping = _rule_based_column_mapping(canonicalized_headers, template_headers)
    if len(upgraded_mapping) > len(base_mapping):
        logger.info(
            "LLM header canonicalization improved column mapping from %s/%s to %s/%s",
            len(base_mapping),
            len(template_headers),
            len(upgraded_mapping),
            len(template_headers),
        )
        return upgraded_mapping
    return base_mapping


def _min_required_mapped_columns(template_headers: List[str]) -> int:
    total = sum(1 for h in template_headers if str(h).strip())
    if total <= 1:
        return total
    if total <= 3:
        return total
    return max(3, int(total * 0.6 + 0.999))


def _clean_value(val: str) -> str:
    """Normalize cell values and drop placeholder tokens."""
    cleaned = str(val or "").strip()
    if cleaned.lower() in _MISSING_VALUE_TOKENS:
        return ""
    return cleaned



def _normalize_match_filename(name: str) -> str:
    stem = Path(str(name or "")).stem
    stem = re.sub(r"^filled_\d+_", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"[_\-\s]+", "", stem)
    stem = re.sub(r"[\(\)\[\]{}]", "", stem)
    stem = stem.replace("填表结果", "").replace("模板", "").replace("template", "").replace("Template", "")
    return stem.lower().strip()


def _looks_generic_template_filename(template_filename: str) -> bool:
    stem = _normalize_match_filename(template_filename)
    if not stem or len(stem) <= 4:
        return True

    generic_tokens = (
        "\u65b0\u5efaxlsx\u5de5\u4f5c\u8868",
        "\u65b0\u5efaexcel\u5de5\u4f5c\u8868",
        "\u65b0\u5efa\u5de5\u4f5c\u8868",
        "xlsx\u5de5\u4f5c\u8868",
        "excel\u5de5\u4f5c\u8868",
        "\u5de5\u4f5c\u8868",
        "worksheet",
        "sheet",
        "book1",
    )
    return any(token in stem for token in generic_tokens)


def _doc_is_structured_source(doc: Document) -> bool:
    return str(doc.file_type or "").lower() in {"xlsx", "xls"}


def _template_prefers_structured_sources(template_filename: str, template_headers: List[str], template_ext: str = "") -> bool:
    ext = str(template_ext or "").lower()
    if ext == ".xlsx":
        return True
    return _looks_generic_template_filename(template_filename) and any(_is_label_like_header(h) for h in template_headers)


def _template_match_keywords(template_filename: str, template_headers: List[str]) -> List[str]:
    keywords: List[str] = []
    template_stem = _normalize_match_filename(template_filename)
    if len(template_stem) >= 4:
        keywords.append(template_stem)

    for header in template_headers:
        for kw in _build_header_keywords(header):
            kw_norm = str(kw or "").strip()
            if len(kw_norm) >= 2:
                keywords.append(kw_norm)

    seen = set()
    ordered: List[str] = []
    for kw in keywords:
        if kw in seen:
            continue
        seen.add(kw)
        ordered.append(kw)
    return ordered[:14]


def _score_doc_for_template(doc: Document, template_filename: str, template_headers: List[str], template_ext: str = "") -> float:
    template_name = _normalize_match_filename(template_filename)
    doc_name = _normalize_match_filename(doc.filename)
    score = 0.0
    generic_template = _looks_generic_template_filename(template_filename)
    prefer_structured = _template_prefers_structured_sources(template_filename, template_headers, template_ext)

    if template_name and doc_name:
        if template_name == doc_name:
            score += 8.0
        score += _similarity(template_name, doc_name) * (2.2 if generic_template else 5.0)

    search_text = f"{doc.filename or ''}\n{(doc.text_content or '')[:16000]}"
    for kw in _template_match_keywords(template_filename, template_headers):
        if kw and kw in search_text:
            score += 0.6

    file_type = str(doc.file_type or "").lower()
    text_len = len((doc.text_content or "").strip())
    if file_type in _NARRATIVE_FILE_TYPES and text_len >= 600:
        score += 0.5
    if file_type in {"xlsx", "xls"}:
        score += 0.35
        if prefer_structured:
            score += 1.8
        if any("gdp" in _normalize_header(h) for h in template_headers):
            score += 0.2
    elif prefer_structured and file_type in {"docx", "doc", "pdf"}:
        score -= 0.4

    return score


def _has_active_heavy_extraction(db: Session, exclude_doc_ids: Optional[List[int]] = None) -> bool:
    query = db.query(Document).filter(Document.status == "parsing", Document.is_current == True)  # noqa: E712
    if exclude_doc_ids:
        query = query.filter(~Document.id.in_(exclude_doc_ids))
    return query.first() is not None


def _resolve_effective_doc_ids(
    db: Session,
    template_filename: str,
    template_headers: List[str],
    doc_ids: Optional[List[int]] = None,
    template_ext: str = "",
) -> Optional[List[int]]:
    if doc_ids:
        return doc_ids

    docs = db.query(Document).filter(Document.is_current == True).all()  # noqa: E712
    if not docs:
        return None

    doc_by_id = {doc.id: doc for doc in docs}
    prefer_structured = _template_prefers_structured_sources(template_filename, template_headers, template_ext)
    generic_template = _looks_generic_template_filename(template_filename)
    active_heavy = _has_active_heavy_extraction(db)

    scored = []
    for doc in docs:
        status = str(doc.status or "").lower()
        if not _doc_is_structured_source(doc) and status != "extracted":
            continue
        score = _score_doc_for_template(doc, template_filename, template_headers, template_ext=template_ext)
        if score > 0:
            scored.append((score, doc.id, doc.filename))

    if not scored:
        return None

    scored.sort(key=lambda item: (-item[0], item[1]))
    top_score = scored[0][0]
    if top_score < 2.0:
        return None

    structured_scored = [item for item in scored if _doc_is_structured_source(doc_by_id[item[1]])]
    if prefer_structured and structured_scored:
        structured_top = structured_scored[0][0]
        if generic_template or active_heavy:
            scored = [item for item in structured_scored if item[0] >= max(2.0, structured_top * 0.72)] or structured_scored
        else:
            retain_floor = max(2.0, max(top_score * 0.72, structured_top * 0.82))
            filtered = [
                item
                for item in scored
                if item[0] >= retain_floor
                and (_doc_is_structured_source(doc_by_id[item[1]]) or item[0] >= structured_top + 1.5)
            ]
            scored = filtered or structured_scored

    scored.sort(key=lambda item: (-item[0], item[1]))
    top_score = scored[0][0]
    selected = [doc_id for score, doc_id, _ in scored if score >= max(2.0, top_score * 0.72)]
    selected = selected[:3]
    logger.info(
        "Auto-selected source docs for %s: %s",
        template_filename,
        [(doc_id, round(score, 2)) for score, doc_id, _ in scored[: len(selected)]],
    )
    return selected or None


def _should_try_text_first(db: Session, doc_ids: Optional[List[int]] = None) -> bool:
    docs = _get_selected_docs(db, doc_ids)
    if not docs:
        return False

    file_types = {str(doc.file_type or "").lower() for doc in docs}
    if file_types.intersection({"xlsx", "xls"}):
        return False

    total_text_chars = sum(len((doc.text_content or "").strip()) for doc in docs)
    if total_text_chars < 500:
        return False

    narrative_docs = 0
    for doc in docs:
        file_type = str(doc.file_type or "").lower()
        doc_text = doc.text_content or ""
        text_len = len(doc_text.strip())
        if file_type in _TEXT_FRIENDLY_TYPES and text_len >= 120:
            narrative_docs += 1
            continue
        if file_type in {"docx", "doc"} and text_len >= 300 and not _looks_like_image_derived_text(doc_text):
            narrative_docs += 1
            continue
        if file_type == "pdf" and text_len >= 500 and not _looks_like_image_derived_text(doc_text):
            narrative_docs += 1

    return narrative_docs == len(docs)


def _extract_tables_from_parsed(parsed: Dict[str, Any]) -> List[Dict]:
    tables: List[Dict] = []
    seen = set()
    for key in ["tables", "sheets"]:
        for tbl in parsed.get(key, []) or []:
            headers = tbl.get("headers", []) or []
            rows = tbl.get("rows", []) or []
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
                tables.append({"headers": headers, "rows": rows})
    return tables


def _is_date_like_header(header: str) -> bool:
    h_norm = _normalize_header(header)
    if not h_norm:
        return False
    return any(token in h_norm for token in ("\u65e5\u671f", "\u65f6\u95f4", "\u5e74", "\u6708", "\u65e5", "date", "time", "month", "day", "year"))


def _is_entity_like_header(header: str) -> bool:
    h_norm = _normalize_header(header)
    if not h_norm:
        return False
    entity_tokens = (
        "\u56fd\u5bb6", "\u5730\u533a", "\u56fd\u5bb6\u5730\u533a", "region", "country", "location",
        "\u57ce\u5e02", "city", "\u7701", "\u7701\u4efd", "\u5dde", "\u540d\u79f0", "name",
        "\u533a\u57df", "entity", "\u9879\u76ee", "\u6307\u6807", "\u7ad9\u70b9",
    )
    return any(token in h_norm for token in entity_tokens)


def _parse_temporal_value(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value

    text = str(value).strip()
    if not text:
        return None

    iso_text = text.replace("/", "-").replace("T", " ")
    try:
        return datetime.fromisoformat(iso_text)
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y.%m.%d", "%Y\u5e74%m\u6708%d\u65e5", "%Y年%m月%d日%H时%M分"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _coerce_numeric_value(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)

    text = str(value).strip()
    if not text:
        return None

    text = text.replace(",", "")
    if text.endswith("%"):
        text = text[:-1]
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
        return None

    try:
        return float(text)
    except ValueError:
        return None


def _is_nonnegative_metric_header(header: str) -> bool:
    h_raw = str(header or "")
    h_norm = _normalize_header(h_raw)
    if not h_norm:
        return False

    negative_allowed_tokens = (
        "\u53d8\u5316",
        "\u6da8\u5e45",
        "\u964d\u5e45",
        "\u589e\u957f",
        "\u589e\u901f",
        "\u540c\u6bd4",
        "\u73af\u6bd4",
        "change",
        "growth",
        "rate",
        "delta",
        "diff",
    )
    if any(token in h_norm for token in negative_allowed_tokens):
        return False

    nonnegative_tokens = (
        "\u6bcf\u65e5",
        "\u65e5",
        "\u65b0\u589e",
        "\u68c0\u6d4b",
        "\u75c5\u4f8b",
        "\u6b7b\u4ea1",
        "\u6cbb\u6108",
        "\u4eba\u53e3",
        "\u4eba\u6570",
        "\u6570\u91cf",
        "\u6570\u91cf",
        "\u5929\u6570",
        "daily",
        "new",
        "test",
        "tests",
        "testing",
        "case",
        "cases",
        "death",
        "deaths",
        "count",
        "counts",
        "population",
    )
    return any(token in h_norm for token in nonnegative_tokens)


def _pick_latest_nonnegative_value(
    items: List[Tuple[datetime, int, int, List[Any]]],
    src_idx: int,
) -> Any:
    fallback_negative = None
    for _, _, _, row in items:
        if src_idx >= len(row):
            continue
        candidate = row[src_idx]
        text = str(candidate).strip()
        if not text:
            continue
        numeric = _coerce_numeric_value(candidate)
        if numeric is None:
            return candidate
        if numeric >= 0:
            return candidate
        if fallback_negative is None:
            fallback_negative = candidate
    return fallback_negative


def _collapse_timeseries_rows_for_template(
    source_headers: List[str],
    source_rows: List[List[Any]],
    col_map: Dict[int, int],
    template_headers: List[str],
    fill_strategy: str = "auto",
) -> List[List[Any]]:
    if not source_rows or not col_map:
        return source_rows
    if str(fill_strategy or "auto").lower() == "detail_first":
        return source_rows

    template_has_date = any(_is_date_like_header(header) for header in template_headers)
    if template_has_date:
        return source_rows

    date_cols = [
        idx for idx, header in enumerate(source_headers)
        if idx not in col_map and _is_date_like_header(header)
    ]
    if not date_cols:
        return source_rows

    entity_cols = [
        src_idx
        for src_idx, tmpl_idx in col_map.items()
        if _is_entity_like_header(source_headers[src_idx]) or _is_entity_like_header(template_headers[tmpl_idx])
    ]
    if not entity_cols:
        return source_rows

    nonnegative_cols = {
        src_idx
        for src_idx, tmpl_idx in col_map.items()
        if _is_nonnegative_metric_header(source_headers[src_idx])
        or _is_nonnegative_metric_header(template_headers[tmpl_idx])
    }

    groups: Dict[Tuple[str, ...], List[Tuple[datetime, int, int, List[Any]]]] = {}
    repeated_groups = 0

    for order, row in enumerate(source_rows):
        key = tuple(str(row[idx]).strip() if idx < len(row) else "" for idx in entity_cols)
        if not any(key):
            continue

        dt_candidates = [
            _parse_temporal_value(row[idx]) for idx in date_cols if idx < len(row)
        ]
        dt = max((candidate for candidate in dt_candidates if candidate is not None), default=None)
        if dt is None:
            continue

        mapped_non_empty = sum(
            1 for src_idx in col_map
            if src_idx < len(row) and str(row[src_idx]).strip()
        )

        if key in groups:
            repeated_groups += 1
        groups.setdefault(key, []).append((dt, mapped_non_empty, order, list(row)))

    if not groups or repeated_groups == 0:
        return source_rows

    collapsed: List[List[Any]] = []
    for items in groups.values():
        items.sort(key=lambda item: (item[0], item[1], -item[2]), reverse=True)
        merged = list(items[0][3])
        for src_idx in col_map:
            if src_idx in nonnegative_cols:
                value = _pick_latest_nonnegative_value(items, src_idx)
            else:
                value = ""
                for _, _, _, row in items:
                    if src_idx < len(row):
                        candidate = str(row[src_idx]).strip()
                        if candidate:
                            value = row[src_idx]
                            break
            if src_idx >= len(merged):
                merged.extend([""] * (src_idx - len(merged) + 1))
            merged[src_idx] = value
        collapsed.append(merged)

    if len(collapsed) >= len(source_rows):
        return source_rows

    if len(collapsed) > max(1, int(len(source_rows) * 0.95)):
        return source_rows

    return collapsed


def _choose_entity_label(source_headers: List[str], template_headers: List[str], col_map: Dict[int, int]) -> str:
    preferred_tokens = (
        ("站点", "站点"),
        ("城市", "城市"),
        ("地区", "地区"),
        ("国家", "对象"),
        ("区域", "地区"),
        ("项目", "项目"),
    )
    header_pool: List[str] = []
    for src_idx, tmpl_idx in col_map.items():
        if src_idx < len(source_headers):
            header_pool.append(str(source_headers[src_idx] or ""))
        if tmpl_idx < len(template_headers):
            header_pool.append(str(template_headers[tmpl_idx] or ""))

    normalized_pool = [_normalize_header(header) for header in header_pool if str(header or "").strip()]
    for token, label in preferred_tokens:
        if any(token in header for header in normalized_pool):
            return label
    return "对象"


def _pick_metric_keyword(template_headers: List[str]) -> str:
    preferred_tokens = (
        ("pm25", "PM2.5"),
        ("pm10", "PM10"),
        ("空气质量", "空气质量"),
        ("金额", "金额"),
        ("收入", "收入"),
        ("数量", "数量"),
        ("订单", "订单"),
        ("病例", "病例"),
        ("人口", "人口"),
    )
    normalized_headers = [_normalize_header(header) for header in template_headers if str(header or "").strip()]
    for token, label in preferred_tokens:
        if any(token in header for header in normalized_headers):
            return label
    if template_headers:
        return str(template_headers[0] or "结果").strip() or "结果"
    return "结果"


def _template_summary(template_headers: List[str], max_count: int = 6) -> List[str]:
    cleaned = [str(header or "").strip() for header in template_headers if str(header or "").strip()]
    return cleaned[:max_count]


def _build_auto_option(
    *,
    recommended_fill_strategy: str,
    recommended_header_match_mode: str,
) -> Dict[str, str]:
    return {
        "id": "auto",
        "label": "交给系统自动判断",
        "description": "系统会按当前模板和文档自动选择更合适的填写方式。",
        "fill_strategy": recommended_fill_strategy,
        "header_match_mode": recommended_header_match_mode,
    }


def _build_fill_strategy_preview_copy(
    scene: str,
    template_headers: List[str],
    diagnostics: Dict[str, Any],
) -> Dict[str, Any]:
    entity_label = str(diagnostics.get("entity_label", "对象") or "对象").strip() or "对象"
    metric_label = str(diagnostics.get("metric_label", "结果") or "结果").strip() or "结果"

    if scene == "timeseries":
        latest_option = {
            "id": "latest_snapshot",
            "label": f"保留每个{entity_label}的最新数据（推荐）",
            "description": f"更贴近结果表结构，通常更快，也更容易填满模板中的{metric_label}字段。",
            "fill_strategy": "latest_snapshot",
            "header_match_mode": "expanded",
        }
        detail_option = {
            "id": "detail_first",
            "label": "保留更多历史记录",
            "description": "尽量保留原始明细，适合希望看到更多历史行的情况。",
            "fill_strategy": "detail_first",
            "header_match_mode": "expanded",
        }
        return {
            "headline": "这份数据有多次记录，请先确认填写方式",
            "reason": f"模板没有时间列，系统识别到同一{entity_label}存在多次记录。建议只保留每个{entity_label}的最新数据，更贴合表格结构，也会更快。",
            "recommended_option_id": latest_option["id"],
            "options": [
                latest_option,
                detail_option,
                _build_auto_option(recommended_fill_strategy="latest_snapshot", recommended_header_match_mode="expanded"),
            ],
        }

    if scene == "summary_detail":
        summary_option = {
            "id": "latest_snapshot",
            "label": "按汇总口径填写（推荐）",
            "description": "优先保留更适合模板的汇总结果，避免把大量明细直接堆进表格。",
            "fill_strategy": "latest_snapshot",
            "header_match_mode": "expanded",
        }
        detail_option = {
            "id": "detail_first",
            "label": "按原始明细展开",
            "description": "尽量保留更多原始记录，适合需要查看详细明细的情况。",
            "fill_strategy": "detail_first",
            "header_match_mode": "expanded",
        }
        return {
            "headline": "这份模板既可以填汇总，也可以填明细",
            "reason": f"系统判断这份模板更像围绕{metric_label}的结果表。按汇总口径填写会更稳，按原始明细展开会保留更多记录。",
            "recommended_option_id": summary_option["id"],
            "options": [
                summary_option,
                detail_option,
                _build_auto_option(recommended_fill_strategy="latest_snapshot", recommended_header_match_mode="expanded"),
            ],
        }

    if scene == "partial_structured":
        missing_fields = diagnostics.get("missing_field_names", []) or []
        missing_hint = "、".join(missing_fields[:3]) if missing_fields else "部分字段"
        partial_option = {
            "id": "partial_fill",
            "label": "先填写已识别字段（推荐）",
            "description": "保留已经匹配到的字段，暂时缺失的列会留空，适合先查看部分结果。",
            "fill_strategy": "partial_fill",
            "header_match_mode": "expanded",
        }
        strict_option = {
            "id": "strict_complete",
            "label": "要求字段更完整",
            "description": "如果核心字段缺得较多，就直接提示需要更合适的数据表。",
            "fill_strategy": "auto",
            "header_match_mode": "expanded",
        }
        return {
            "headline": "这份数据可以先填一部分字段，请先确认填写方式",
            "reason": f"系统已经识别到部分模板字段，但像{missing_hint}等列在源数据中暂未找到。你可以先生成部分结果，也可以保持严格要求。",
            "recommended_option_id": partial_option["id"],
            "options": [
                partial_option,
                strict_option,
                _build_auto_option(recommended_fill_strategy="auto", recommended_header_match_mode="expanded"),
            ],
        }

    strict_option = {
        "id": "strict_match",
        "label": "仅使用严格匹配",
        "description": "只接受更明确的字段对应关系，结果更保守。",
        "fill_strategy": "auto",
        "header_match_mode": "normal",
    }
    expanded_option = {
        "id": "expanded_match",
        "label": "允许匹配相近字段（推荐）",
        "description": "会主动识别更接近的字段名称，通常能减少漏填。",
        "fill_strategy": "auto",
        "header_match_mode": "expanded",
    }
    return {
        "headline": "字段名称有差异，请先确认匹配方式",
        "reason": f"源文档和模板字段名称不完全一致。允许匹配相近字段，通常能更顺利地填入{metric_label}等内容。",
        "recommended_option_id": expanded_option["id"],
        "options": [
            expanded_option,
            strict_option,
            _build_auto_option(recommended_fill_strategy="auto", recommended_header_match_mode="expanded"),
        ],
    }


def _refine_fill_strategy_preview_with_llm(
    scene: str,
    template_headers: List[str],
    diagnostics: Dict[str, Any],
    preview: Dict[str, Any],
) -> Dict[str, Any]:
    try:
        from services.llm_service import llm_service

        refined = llm_service.rewrite_fill_strategy_copy(
            scene=scene,
            template_headers=_template_summary(template_headers),
            diagnostics=diagnostics,
            preview=preview,
            timeout_seconds=4.0,
        )
    except Exception:
        refined = {}

    if not refined:
        return preview

    result = dict(preview)
    headline = str(refined.get("headline", "") or "").strip()
    reason = str(refined.get("reason", "") or "").strip()
    if headline:
        result["headline"] = headline
    if reason:
        result["reason"] = reason

    refined_options = refined.get("options", [])
    if isinstance(refined_options, list):
        by_id = {
            str(option.get("id", "") or ""): option
            for option in result.get("options", [])
            if isinstance(option, dict)
        }
        merged_options: List[Dict[str, Any]] = []
        for item in refined_options:
            if not isinstance(item, dict):
                continue
            option_id = str(item.get("id", "") or "").strip()
            if option_id not in by_id:
                continue
            merged = dict(by_id[option_id])
            if str(item.get("label", "") or "").strip():
                merged["label"] = str(item["label"]).strip()
            if str(item.get("description", "") or "").strip():
                merged["description"] = str(item["description"]).strip()
            merged_options.append(merged)
        if merged_options:
            known_ids = {option["id"] for option in merged_options}
            for option in result.get("options", []):
                if option.get("id") not in known_ids:
                    merged_options.append(option)
            result["options"] = merged_options

    return result


def _refine_constraint_conflict_with_llm(conflict: Dict[str, Any]) -> Dict[str, Any]:
    try:
        from services.llm_service import llm_service

        refined = llm_service.rewrite_constraint_conflict_copy(conflict, timeout_seconds=4.0)
    except Exception:
        refined = {}

    if not refined:
        return conflict

    result = dict(conflict)
    headline = str(refined.get("headline", "") or "").strip()
    reason = str(refined.get("reason", "") or "").strip()
    if headline:
        result["headline"] = headline
    if reason:
        result["reason"] = reason

    refined_options = refined.get("options", [])
    if isinstance(refined_options, list):
        by_id = {
            str(option.get("id", "") or ""): option
            for option in result.get("options", []) or []
            if isinstance(option, dict)
        }
        merged_options: List[Dict[str, Any]] = []
        for item in refined_options:
            if not isinstance(item, dict):
                continue
            option_id = str(item.get("id", "") or "").strip()
            if option_id not in by_id:
                continue
            merged = dict(by_id[option_id])
            if str(item.get("label", "") or "").strip():
                merged["label"] = str(item["label"]).strip()
            if str(item.get("description", "") or "").strip():
                merged["description"] = str(item["description"]).strip()
            merged_options.append(merged)
        if merged_options:
            known_ids = {option["id"] for option in merged_options}
            for option in result.get("options", []) or []:
                if option.get("id") not in known_ids:
                    merged_options.append(option)
            result["options"] = merged_options
    return result


def _apply_constraint_preview(
    preview: Dict[str, Any],
    constraint_result: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    if not constraint_result or not constraint_result.get("active"):
        return preview

    result = dict(preview)
    result["constraint_active"] = True
    result["constraint_summary"] = list(constraint_result.get("summary_rows", []) or [])
    parsed = dict(constraint_result.get("parsed", {}) or {})

    conflict = constraint_result.get("conflict")
    if not conflict:
        preserve_matches = str(parsed.get("preserve_matches", "") or "").strip().lower()
        diagnostics = dict(result.get("diagnostics", {}) or {})
        diagnostics["constraint_active"] = True
        diagnostics["constraint_preserve_matches"] = preserve_matches
        result["diagnostics"] = diagnostics
        if preserve_matches == "all_matching":
            result["should_prompt_user"] = False
            result["headline"] = "已按约束优先保留全部匹配记录"
            result["reason"] = "系统会先按约束筛选，再尽量保留所有符合条件的记录；如果模板无法安全表达这些差异，会先明确提示你确认。"
        elif preserve_matches == "latest_snapshot":
            result["should_prompt_user"] = False
            result["headline"] = "已按约束优先保留最新结果"
            result["reason"] = "系统会先按约束筛选，再优先保留每个对象较新的结果，以贴合当前模板结构。"
        return result

    conflict_payload = _refine_constraint_conflict_with_llm(dict(conflict))
    diagnostics = dict(result.get("diagnostics", {}) or {})
    diagnostics["constraint_conflict_code"] = str(conflict_payload.get("code", "") or "")
    diagnostics["constraint_active"] = True
    return {
        "should_prompt_user": True,
        "recommended_option_id": str(conflict_payload.get("recommended_option_id", "auto") or "auto"),
        "headline": str(conflict_payload.get("headline", "") or "").strip() or result.get("headline", ""),
        "reason": str(conflict_payload.get("reason", "") or "").strip() or result.get("reason", ""),
        "options": list(conflict_payload.get("options", []) or result.get("options", []) or []),
        "diagnostics": diagnostics,
        "constraint_active": True,
        "constraint_summary": list(constraint_result.get("summary_rows", []) or []),
        "constraint_conflict": conflict_payload,
    }


def _constraint_bounds(parsed: Dict[str, Any]) -> Tuple[Optional[datetime], Optional[datetime]]:
    date_range = parsed.get("date_range") or {}
    start_raw = str(date_range.get("start", "") or "").strip()
    end_raw = str(date_range.get("end", "") or "").strip()
    start_dt = _parse_temporal_value(start_raw) if start_raw else None
    end_dt = _parse_temporal_value(end_raw) if end_raw else None
    if end_dt is not None and not re.search(r"\d{1,2}:\d{2}", end_raw):
        end_dt = end_dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start_dt, end_dt


def _constraint_entity_headers(level: str) -> Tuple[str, ...]:
    mapping = {
        "country": ("\u56fd\u5bb6", "\u56fd\u5bb6/\u5730\u533a", "\u56fd\u5bb6\u5730\u533a", "country", "country/region", "region"),
        "province": ("\u7701", "\u7701\u4efd", "\u5dde", "province", "state", "province_state"),
        "city": ("\u57ce\u5e02", "city"),
        "site": ("\u7ad9\u70b9", "\u76d1\u6d4b\u70b9", "site", "station"),
        "product": ("\u5546\u54c1", "product", "sku"),
        "person": ("\u4eba\u5458", "\u7528\u6237", "person", "user"),
    }
    return mapping.get(level, ())


def _intersect_constraint_date_ranges(
    base_range: Optional[Dict[str, Any]],
    local_range: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not base_range and not local_range:
        return None
    if not base_range:
        return dict(local_range or {})
    if not local_range:
        return dict(base_range or {})

    start_candidates = [
        _parse_temporal_value((base_range or {}).get("start")),
        _parse_temporal_value((local_range or {}).get("start")),
    ]
    end_candidates = [
        _parse_temporal_value((base_range or {}).get("end")),
        _parse_temporal_value((local_range or {}).get("end")),
    ]
    starts = [dt for dt in start_candidates if dt is not None]
    ends = [dt for dt in end_candidates if dt is not None]
    start_dt = max(starts) if starts else None
    end_dt = min(ends) if ends else None
    if start_dt and end_dt and start_dt > end_dt:
        return {"start": start_dt.strftime("%Y-%m-%d %H:%M:%S"), "end": end_dt.strftime("%Y-%m-%d %H:%M:%S"), "invalid": True}
    return {
        "start": start_dt.strftime("%Y-%m-%d %H:%M:%S") if start_dt else str((base_range or {}).get("start") or (local_range or {}).get("start") or ""),
        "end": end_dt.strftime("%Y-%m-%d %H:%M:%S") if end_dt else str((base_range or {}).get("end") or (local_range or {}).get("end") or ""),
    }


def _merge_entity_scope(
    base_scope: Optional[Dict[str, Any]],
    local_scope: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    base_scope = dict(base_scope or {})
    local_scope = dict(local_scope or {})
    level = str(local_scope.get("level", "") or base_scope.get("level", "") or "").strip()
    base_include = [str(item or "").strip() for item in base_scope.get("include", []) or [] if str(item or "").strip()]
    local_include = [str(item or "").strip() for item in local_scope.get("include", []) or [] if str(item or "").strip()]
    if base_include and local_include:
        include = [item for item in local_include if item in set(base_include)]
    else:
        include = local_include or base_include
    exclude = []
    for item in list(base_scope.get("exclude", []) or []) + list(local_scope.get("exclude", []) or []):
        value = str(item or "").strip()
        if value and value not in exclude:
            exclude.append(value)
    return {"level": level, "include": include, "exclude": exclude}


def _merge_constraint_results(
    base_constraint_result: Optional[Dict[str, Any]],
    local_constraints: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    local_constraints = dict(local_constraints or {})
    if not local_constraints or not local_constraints.get("active"):
        return base_constraint_result

    if not base_constraint_result or not base_constraint_result.get("active"):
        return {
            "active": True,
            "parsed": {
                "date_range": dict(local_constraints.get("date_range") or {}),
                "entity_scope": dict(local_constraints.get("entity_scope") or {}),
            },
            "summary_rows": [],
            "template_summary": {},
            "source_summaries": [],
            "conflict": None,
        }

    merged = dict(base_constraint_result)
    parsed = dict((base_constraint_result.get("parsed") or {}))
    parsed["date_range"] = _intersect_constraint_date_ranges(parsed.get("date_range"), local_constraints.get("date_range"))
    parsed["entity_scope"] = _merge_entity_scope(parsed.get("entity_scope"), local_constraints.get("entity_scope"))
    merged["parsed"] = parsed
    merged["active"] = True
    return merged


def _sheet_section_context_signature(sheet: Dict[str, Any]) -> Tuple[Any, ...]:
    section_context = dict(sheet.get("section_context") or {})
    local_constraints = dict(section_context.get("local_constraints") or {})
    entity_scope = dict(local_constraints.get("entity_scope") or {})
    date_range = dict(local_constraints.get("date_range") or {})
    include = tuple(sorted(str(item or "").strip() for item in entity_scope.get("include", []) or [] if str(item or "").strip()))
    exclude = tuple(sorted(str(item or "").strip() for item in entity_scope.get("exclude", []) or [] if str(item or "").strip()))
    return (
        bool(local_constraints.get("active")),
        str(entity_scope.get("level", "") or "").strip(),
        include,
        exclude,
        str(date_range.get("start", "") or "").strip(),
        str(date_range.get("end", "") or "").strip(),
    )


def _refine_constraint_result_for_sheet_context(
    sheet: Dict[str, Any],
    source_tables: List[Dict[str, Any]],
    constraint_result: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not constraint_result or not constraint_result.get("active") or not source_tables:
        return constraint_result

    parsed = dict((constraint_result.get("parsed") or {}))
    entity_scope = dict(parsed.get("entity_scope") or {})
    level = str(entity_scope.get("level", "") or "").strip()
    include_values = [str(item or "").strip() for item in entity_scope.get("include", []) or [] if str(item or "").strip()]
    if not level:
        return constraint_result

    section_text = str(((sheet.get("section_context") or {}).get("text") or "")).strip()
    if not section_text:
        return constraint_result

    available_entities: List[str] = []
    seen = set()
    probe_parsed = {"entity_scope": {"level": level}}
    for table in source_tables:
        headers = list(table.get("headers", []) or [])
        rows = list(table.get("rows", []) or [])
        entity_cols = _find_constraint_entity_columns(headers, probe_parsed)
        if not entity_cols:
            continue
        for row in rows:
            for col_idx in entity_cols:
                if col_idx >= len(row):
                    continue
                value = _clean_value(row[col_idx])
                if not value or value in seen:
                    continue
                seen.add(value)
                available_entities.append(value)
            if len(available_entities) >= 200:
                break
        if len(available_entities) >= 200:
            break

    if not available_entities:
        return constraint_result

    scoped_matches = [
        value
        for value in available_entities
        if value
        and re.search(rf"{re.escape(value)}(?=各(?:监测站点|站点|区域|行政区|区县))", section_text)
    ]
    direct_matches = scoped_matches or [value for value in available_entities if value and value in section_text]
    if not direct_matches:
        return constraint_result

    refined_include: List[str] = []
    for value in sorted(direct_matches, key=len, reverse=True):
        if value not in refined_include:
            refined_include.append(value)

    if include_values and set(refined_include) == set(include_values):
        return constraint_result

    refined = dict(constraint_result)
    refined_parsed = dict(parsed)
    refined_parsed["entity_scope"] = {
        "level": level,
        "include": refined_include,
        "exclude": list(entity_scope.get("exclude", []) or []),
    }
    refined["parsed"] = refined_parsed
    return refined


def _find_constraint_entity_columns(headers: List[str], parsed: Dict[str, Any]) -> List[int]:
    level = str((parsed.get("entity_scope") or {}).get("level", "") or "").strip()
    normalized_headers = [_normalize_header(header) for header in headers]
    target_hints = tuple(_normalize_header(item) for item in _constraint_entity_headers(level))
    matches: List[int] = []
    if target_hints:
        for idx, header in enumerate(normalized_headers):
            if any(hint and hint in header for hint in target_hints):
                matches.append(idx)
    if matches:
        return matches
    return [idx for idx, header in enumerate(headers) if _is_entity_like_header(header)]


def _select_constraint_date_columns(headers: List[str]) -> List[int]:
    preferred: List[int] = []
    fallback: List[int] = []
    for idx, header in enumerate(headers):
        if not _is_date_like_header(header):
            continue
        normalized = _normalize_header(header)
        if any(token in normalized for token in ("创建", "更新", "最后更新", "modified", "updated", "created")):
            fallback.append(idx)
        else:
            preferred.append(idx)
    return preferred or fallback


def _filter_rows_by_constraints(
    headers: List[str],
    rows: List[List[Any]],
    parsed: Dict[str, Any],
) -> List[List[Any]]:
    if not rows:
        return rows

    start_dt, end_dt = _constraint_bounds(parsed)
    entity_scope = parsed.get("entity_scope") or {}
    include_values = {str(item or "").strip().lower() for item in entity_scope.get("include", []) or [] if str(item or "").strip()}
    exclude_values = {str(item or "").strip().lower() for item in entity_scope.get("exclude", []) or [] if str(item or "").strip()}
    date_cols = _select_constraint_date_columns(headers)
    entity_cols = _find_constraint_entity_columns(headers, parsed)

    if not start_dt and not end_dt and not include_values and not exclude_values:
        return rows

    filtered: List[List[Any]] = []
    for row in rows:
        if date_cols and (start_dt or end_dt):
            dt_candidates = [_parse_temporal_value(row[idx]) for idx in date_cols if idx < len(row)]
            row_dt = next((item for item in dt_candidates if item is not None), None)
            if row_dt is not None:
                if start_dt and row_dt < start_dt:
                    continue
                if end_dt and row_dt > end_dt:
                    continue
        if entity_cols and (include_values or exclude_values):
            row_entities = {
                str(row[idx]).strip().lower()
                for idx in entity_cols
                if idx < len(row) and str(row[idx]).strip()
            }
            if include_values and row_entities and row_entities.isdisjoint(include_values):
                continue
            if exclude_values and row_entities.intersection(exclude_values):
                continue
        filtered.append(row)
    return filtered


def _merge_structured_tables_for_constraints(
    source_tables: List[Dict[str, Any]],
    template_headers: List[str],
    header_match_mode: str,
) -> Optional[List[Dict[str, Any]]]:
    if len(source_tables) < 2 or not any(_is_date_like_header(header) for header in template_headers):
        return None

    merged_rows_by_key: Dict[Tuple[str, ...], Dict[str, Any]] = {}
    template_len = len(template_headers)
    saw_any = False

    for order, src in enumerate(source_tables):
        headers = list(src.get("headers", []) or [])
        rows = list(src.get("rows", []) or [])
        if not headers or not rows:
            continue
        col_map = _find_best_column_mapping(headers, template_headers, source_rows=rows, header_match_mode=header_match_mode)
        if not col_map:
            continue
        mapped_template_indices = set(col_map.values())
        date_template_indices = [tmpl_idx for tmpl_idx in mapped_template_indices if _is_date_like_header(template_headers[tmpl_idx])]
        entity_template_indices = [tmpl_idx for tmpl_idx in mapped_template_indices if _is_entity_like_header(template_headers[tmpl_idx])]
        if not date_template_indices or not entity_template_indices:
            continue

        for row in rows:
            cells = [""] * template_len
            for src_idx, tmpl_idx in col_map.items():
                if src_idx >= len(row):
                    continue
                value = _clean_value(row[src_idx])
                if value:
                    cells[tmpl_idx] = value
            if not any(cells):
                continue
            key = tuple(cells[idx] for idx in sorted(entity_template_indices + date_template_indices))
            if not any(key):
                continue
            saw_any = True
            existing = merged_rows_by_key.get(key)
            if existing is None:
                merged_rows_by_key[key] = {"cells": cells, "order": order, "sort_key": key}
                continue
            existing_cells = existing["cells"]
            for idx, value in enumerate(cells):
                if value and not existing_cells[idx]:
                    existing_cells[idx] = value

    if not saw_any:
        return None

    merged_rows = [item["cells"] for item in sorted(merged_rows_by_key.values(), key=lambda item: (item["order"], item["sort_key"]))]
    return [{"headers": list(template_headers), "rows": merged_rows, "filename": "constraint_merged", "row_count": len(merged_rows)}]


def _prepare_source_tables_for_constraints(
    source_tables: List[Dict[str, Any]],
    template_headers: List[str],
    *,
    constraint_result: Optional[Dict[str, Any]],
    fill_strategy: str,
    header_match_mode: str,
) -> Tuple[List[Dict[str, Any]], str]:
    if not source_tables or not constraint_result or not constraint_result.get("active"):
        return source_tables, fill_strategy

    parsed = dict(constraint_result.get("parsed", {}) or {})
    effective_fill_strategy = str(fill_strategy or "auto").lower()
    merge_policy = str(parsed.get("merge_policy", "") or "").strip().lower()
    preserve_matches = str(parsed.get("preserve_matches", "") or "").strip().lower()

    if merge_policy == "auto":
        if preserve_matches == "all_matching":
            merge_policy = "combine_all_matching"
        elif preserve_matches == "latest_snapshot":
            merge_policy = "latest_snapshot"

    if effective_fill_strategy == "auto" and merge_policy in {"latest_snapshot", "detail_first"}:
        effective_fill_strategy = merge_policy
    elif effective_fill_strategy == "auto" and merge_policy == "combine_all_matching":
        effective_fill_strategy = "detail_first"

    filtered_tables: List[Dict[str, Any]] = []
    for table in source_tables:
        headers = list(table.get("headers", []) or [])
        rows = list(table.get("rows", []) or [])
        filtered_rows = _filter_rows_by_constraints(headers, rows, parsed)
        next_table = dict(table)
        next_table["headers"] = headers
        next_table["rows"] = filtered_rows
        next_table["row_count"] = int(table.get("row_count", len(filtered_rows)) or len(filtered_rows))
        filtered_tables.append(next_table)

    if merge_policy == "combine_all_matching":
        merged_tables = _merge_structured_tables_for_constraints(filtered_tables, template_headers, header_match_mode)
        if merged_tables:
            return merged_tables, "detail_first" if effective_fill_strategy == "auto" else effective_fill_strategy

    return filtered_tables, effective_fill_strategy


def _build_fill_strategy_preview(
    template_filename: str,
    template_headers: List[str],
    source_tables: List[Dict[str, Any]],
    source_file_types: List[str],
) -> Dict[str, Any]:
    normalized_headers = [str(header or "").strip() for header in template_headers if str(header or "").strip()]
    default_preview = {
        "should_prompt_user": False,
        "recommended_option_id": "auto",
        "headline": "系统将自动选择填写方式",
        "reason": "当前文件结构比较明确，系统会直接按更合适的方式填写。",
        "options": [
            _build_auto_option(recommended_fill_strategy="auto", recommended_header_match_mode="expanded"),
        ],
        "diagnostics": {
            "scene": "default",
            "template_headers": _template_summary(normalized_headers),
            "template_filename": template_filename,
        },
    }
    if not normalized_headers or not source_tables:
        return default_preview

    best_strict: Dict[str, Any] = {}
    best_expanded: Dict[str, Any] = {}
    for table in source_tables:
        headers = table.get("headers", []) or []
        rows = table.get("rows", []) or []
        strict_map = _rule_based_column_mapping(headers, normalized_headers, include_fuzzy=False)
        expanded_map = _find_best_column_mapping(headers, normalized_headers, source_rows=rows, header_match_mode="expanded")
        row_count = int(table.get("row_count", len(rows)) or len(rows))
        candidate_common = {
            "table": table,
            "strict_map": strict_map,
            "expanded_map": expanded_map,
            "row_count": row_count,
        }
        if not best_strict or len(strict_map) > len(best_strict.get("strict_map", {})):
            best_strict = candidate_common
        if (
            not best_expanded
            or len(expanded_map) > len(best_expanded.get("expanded_map", {}))
            or (
                len(expanded_map) == len(best_expanded.get("expanded_map", {}))
                and row_count > int(best_expanded.get("row_count", 0) or 0)
            )
        ):
            best_expanded = candidate_common

    if not best_expanded:
        return default_preview

    source_headers = best_expanded["table"].get("headers", []) or []
    source_rows = best_expanded["table"].get("rows", []) or []
    expanded_map = best_expanded.get("expanded_map", {}) or {}
    strict_map = best_strict.get("strict_map", {}) or {}
    entity_label = _choose_entity_label(source_headers, normalized_headers, expanded_map or strict_map)
    metric_label = _pick_metric_keyword(normalized_headers)
    diagnostics = {
        "scene": "default",
        "template_headers": _template_summary(normalized_headers),
        "template_filename": template_filename,
        "entity_label": entity_label,
        "metric_label": metric_label,
        "strict_match_count": len(strict_map),
        "expanded_match_count": len(expanded_map),
        "source_row_count": int(best_expanded.get("row_count", 0) or 0),
        "source_file_types": source_file_types,
    }
    diagnostics["missing_field_names"] = [
        str(normalized_headers[idx] or "").strip()
        for idx in range(len(normalized_headers))
        if idx not in set(expanded_map.values())
        and str(normalized_headers[idx] or "").strip()
        and not _is_identifier_like_header(normalized_headers[idx])
    ][:12]

    collapsed_rows = _collapse_timeseries_rows_for_template(
        source_headers,
        source_rows,
        expanded_map,
        normalized_headers,
        fill_strategy="latest_snapshot",
    ) if expanded_map else source_rows
    estimated_collapsed_count = len(collapsed_rows)
    diagnostics["collapsed_row_count"] = estimated_collapsed_count
    row_count_gap = max(0, int(best_expanded.get("row_count", 0) or 0) - estimated_collapsed_count)
    diagnostics["row_count_gap"] = row_count_gap

    scene = "default"
    should_prompt_user = False
    if expanded_map and estimated_collapsed_count > 0 and row_count_gap >= max(20, int(best_expanded.get("row_count", 0) * 0.3)):
        scene = "timeseries" if any(_is_date_like_header(header) for header in source_headers) else "summary_detail"
        should_prompt_user = True
    elif (
        any(file_type in {"xlsx", "xls"} for file_type in source_file_types)
        and len(expanded_map) >= max(4, int(len(normalized_headers) * 0.35))
        and len(expanded_map) < _min_required_mapped_columns(normalized_headers)
        and diagnostics["missing_field_names"]
    ):
        scene = "partial_structured"
        should_prompt_user = True
    elif len(expanded_map) >= max(2, len(strict_map) + 2) and len(expanded_map) >= _min_required_mapped_columns(normalized_headers):
        scene = "header_match"
        should_prompt_user = True

    diagnostics["scene"] = scene
    if not should_prompt_user:
        return default_preview | {
            "diagnostics": diagnostics,
            "reason": (
                "系统已根据模板和源文档自动选择更合适的填写方式。"
                if source_tables
                else default_preview["reason"]
            ),
        }

    preview = _build_fill_strategy_preview_copy(scene, normalized_headers, diagnostics)
    preview["should_prompt_user"] = True
    preview["diagnostics"] = diagnostics
    preview = _refine_fill_strategy_preview_with_llm(scene, normalized_headers, diagnostics, preview)
    return preview


def _split_named_entities(raw: str) -> List[str]:
    cleaned = str(raw or "")
    cleaned = re.sub(r"(\u5206\u522b|\u4ee5\u53ca|\u53ca\u5176|\u7b49)$", "", cleaned)
    cleaned = re.sub(r"[\u548c\u53ca\u4e0e]", "\u3001", cleaned)
    parts = [
        p.strip(" \u3001\uff0c,\uff1b;\u3002")
        for p in re.split(r"[\u3001\uff0c,\uff1b;]", cleaned)
        if p.strip(" \u3001\uff0c,\uff1b;\u3002")
    ]
    return [p for p in parts if 1 < len(p) <= 16]


def _split_metric_values(raw: str, expect_percent: bool = False) -> List[str]:
    if expect_percent:
        return re.findall(r"\d+(?:\.\d+)?%", raw or "")
    return re.findall(r"\d+(?:\.\d+)?", raw or "")


# ============================================================
# 閺佺増宓佸┃鎰摜閻?
# ============================================================

def _build_tables_from_db_text(db: Session, doc) -> List[Dict]:
    """Build structured tables from stored text_content, avoiding file re-parse.

    When a document has been extracted, its text_content contains native table
    content (word tables parsed as text lines with ' | ' delimiters) and
    image-table content marked with [表格N] / [图片表格N-M] headers.
    We can reconstruct headers + rows from these markers.
    """
    text_content = str(doc.text_content or "").strip()
    if not text_content:
        return []

    tables: List[Dict] = []
    lines = text_content.split("\n")
    current_table_lines: List[str] = []
    in_table = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[表格") or stripped.startswith("[图片表格"):
            # Flush previous table
            if current_table_lines:
                tbl = _parse_pipe_delimited_table(current_table_lines)
                if tbl:
                    tables.append(tbl)
            current_table_lines = []
            in_table = True
            continue

        if in_table:
            if " | " in stripped and stripped:
                current_table_lines.append(stripped)
            elif stripped.startswith("[") or stripped.startswith("#") or not stripped:
                # End of table block
                if current_table_lines:
                    tbl = _parse_pipe_delimited_table(current_table_lines)
                    if tbl:
                        tables.append(tbl)
                    current_table_lines = []
                in_table = False if (stripped.startswith("#") or not stripped) else in_table

    # Flush last table
    if current_table_lines:
        tbl = _parse_pipe_delimited_table(current_table_lines)
        if tbl:
            tables.append(tbl)

    return tables


def _parse_pipe_delimited_table(lines: List[str]) -> Optional[Dict]:
    """Parse pipe-delimited lines into a headers + rows dict."""
    if not lines:
        return None

    rows = [
        [cell.strip() for cell in line.split(" | ")]
        for line in lines
    ]

    if len(rows) < 2:
        return None

    headers = rows[0]
    data_rows = rows[1:]

    if not any(h for h in headers):
        return None

    return {"headers": headers, "rows": data_rows}


def _get_source_table_data(db: Session, doc_ids: list = None) -> List[Dict]:
    """Strategy A: parse structured tables from selected source documents."""
    tables = []
    doc_query = db.query(Document).filter(Document.is_current == True)  # noqa: E712
    if doc_ids:
        doc_query = doc_query.filter(Document.id.in_(doc_ids))
    docs = doc_query.all()

    for doc in docs:
        file_type = str(doc.file_type or "").lower()
        if file_type not in {"xlsx", "xls"} and str(doc.status or "").lower() != "extracted":
            continue
        if not os.path.exists(doc.file_path):
            continue
        try:
            if file_type in {"xlsx", "xls"}:
                # xlsx: must parse directly for structured table layout
                parser = get_parser(doc.file_path)
                try:
                    parsed = parser.parse(doc.file_path, profile="balanced")
                except TypeError:
                    parsed = parser.parse(doc.file_path)
                extracted_tables = _extract_tables_from_parsed(parsed)
            else:
                # docx/txt/md: reuse stored text_content to avoid re-parsing
                # (eliminates ~30s of redundant OCR for image-heavy docx)
                extracted_tables = _build_tables_from_db_text(db, doc)
                if not extracted_tables:
                    # Fallback: re-parse if no usable data in DB
                    parser = get_parser(doc.file_path)
                    try:
                        parsed = parser.parse(doc.file_path, profile="balanced")
                    except TypeError:
                        parsed = parser.parse(doc.file_path)
                    extracted_tables = _extract_tables_from_parsed(parsed)
            for table in extracted_tables:
                table["filename"] = str(doc.filename or "")
                table["doc_id"] = int(doc.id)
                table["file_type"] = file_type
            tables.extend(extracted_tables)
        except Exception as e:
            logger.error(f"Failed to parse structured tables from {doc.filename}: {e}")
    return tables


def _parse_text_to_records(text: str) -> List[Dict[str, str]]:
    """Parse simple key/value narrative text into record dictionaries."""
    if not text:
        return []

    raw_segments = re.split(r"\n\s*\n", str(text))
    segments = [seg.strip() for seg in raw_segments if seg and seg.strip()]
    if len(segments) <= 1:
        segments = [line.strip() for line in str(text).splitlines() if line.strip()]

    records: List[Dict[str, str]] = []
    for segment in segments:
        record: Dict[str, str] = {}
        lines = [line.strip() for line in segment.splitlines() if line.strip()]
        if not lines:
            continue

        for line in lines:
            candidate = line.lstrip("-*0123456789. ")
            parts = re.split(r"\s*[:锛?]\s*", candidate, maxsplit=1)
            if len(parts) != 2:
                parts = re.split(r"\s{2,}", candidate, maxsplit=1)
            if len(parts) != 2:
                continue
            key = _clean_value(parts[0])
            value = _clean_value(parts[1])
            if not key or not value:
                continue
            record[key] = value

        if not record and len(lines) >= 2:
            inferred: Dict[str, str] = {}
            for idx, value in enumerate(lines[1:], start=1):
                cleaned = _clean_value(value)
                if cleaned:
                    inferred[f"field_{idx}"] = cleaned
            if inferred:
                inferred["title"] = _clean_value(lines[0])
                record = inferred

        if record:
            records.append(record)

    # Quality filter: remove footnote/annotation records that pollute downstream matching
    records = [
        rec for rec in records
        if not all(
            (k.startswith('[') or k.startswith('注') or len(str(v)) > 200)
            for k, v in rec.items()
        )
    ]
    return records

def _get_records_from_text(db: Session, template_headers: List[str], doc_ids: list = None) -> List[Dict]:
    """Strategy B: parse text records from source documents and map them to template columns."""
    doc_query = db.query(Document).filter(Document.status == "extracted", Document.is_current == True)  # noqa: E712
    if doc_ids:
        doc_query = doc_query.filter(Document.id.in_(doc_ids))
    docs = doc_query.all()

    all_records = []
    for doc in docs:
        text = doc.text_content or ""
        if not text:
            continue
        records = _parse_text_to_records(text)
        if records:
            logger.info("Parsed %s text records from %s", len(records), doc.filename)
            all_records.extend(records)

    if not all_records:
        return []

    # 瀵よ櫣鐝涚€涙顔岄崥宥呭煂濡剝婢橀崚妤冩畱閺勭姴鐨?
    all_field_names = set()
    for rec in all_records:
        all_field_names.update(rec.keys())

    field_to_col = {}
    used_cols = set()
    for fn in all_field_names:
        best_score, best_col = 0.0, -1
        for ci, ch in enumerate(template_headers):
            if ci in used_cols:
                continue
            sample_value = ""
            for rec in all_records:
                if fn in rec:
                    sample_value = rec.get(fn, "")
                    break
            score = _semantic_template_field_score(ch, fn, sample_value)
            if score > best_score:
                best_score = score
                best_col = ci
        if best_col >= 0 and best_score >= 0.52:
            field_to_col[fn] = best_col
            used_cols.add(best_col)

    logger.info("Mapped text fields to template columns: %s", field_to_col)

    # 鏉烆剚宕叉稉鐑樐侀弶鑳攽
    filled_rows = []
    for i, rec in enumerate(all_records):
        cells = {}
        for fn, fv in rec.items():
            if fn in field_to_col:
                cleaned = _clean_value(fv)
                if cleaned:
                    cells[str(field_to_col[fn])] = cleaned
        if cells:
            filled_rows.append({"row_index": i, "cells": cells})

    return filled_rows


def _get_records_from_extracted_data(db: Session, template_headers: List[str], doc_ids: list = None) -> List[Dict]:
    """Strategy C: collect ExtractedData values and map them back to template columns."""
    if doc_ids:
        all_extracted = db.query(ExtractedData).filter(
            ExtractedData.document_id.in_(doc_ids)
        ).order_by(ExtractedData.id).all()
    else:
        all_extracted = (
            db.query(ExtractedData)
            .join(Document, ExtractedData.document_id == Document.id)
            .filter(Document.is_current == True)  # noqa: E712
            .order_by(ExtractedData.id)
            .all()
        )

    if not all_extracted:
        logger.info("No ExtractedData records available for semantic matching")
        return []

    logger.info(f"ExtractedData candidates: {len(all_extracted)} for headers {template_headers}")

    # 閹稿鍨弨鍫曟肠閸?
    col_values = {}
    for ed in all_extracted:
        fn = ed.field_name
        fv = ed.field_value
        if not fn or not fv:
            continue
        fv = _clean_value(fv)

        best_col, best_score = -1, 0.0
        for ci, ch in enumerate(template_headers):
            score = _semantic_template_field_score(ch, fn, fv)
            if score > best_score:
                best_score = score
                best_col = ci

        if best_col >= 0 and best_score >= 0.52:
            if best_col not in col_values:
                col_values[best_col] = []
            col_values[best_col].append(fv)

    if not col_values:
        logger.info("No extracted values matched template columns")
        return []

    for ci, vals in col_values.items():
        cn = template_headers[ci] if ci < len(template_headers) else f"col{ci}"
        logger.info("Column %s collected %s values", cn, len(vals))

    # 閹峰鎽奸柊宥咁嚠
    max_rows = max(len(v) for v in col_values.values())
    rows = []
    for i in range(max_rows):
        cells = {}
        for ci, vals in col_values.items():
            if i < len(vals) and vals[i]:
                cells[str(ci)] = vals[i]
        if cells:
            rows.append({"row_index": i, "cells": cells})

    logger.info("Built %s rows from %s extracted columns", len(rows), len(col_values))
    return rows


# ============================================================
# LLM 鐠囶厺绠熼崗婊冪俺鐏?
# ============================================================


def _collect_source_text(db: Session, doc_ids: list = None) -> str:
    doc_query = db.query(Document).filter(Document.status == "extracted", Document.is_current == True)  # noqa: E712
    if doc_ids:
        doc_query = doc_query.filter(Document.id.in_(doc_ids))
    docs = doc_query.all()
    return "\n\n".join(d.text_content for d in docs if d.text_content)


def _split_source_text_segments(text: str, max_segments: int = 120) -> List[str]:
    if not text:
        return []

    segments: List[str] = []
    seen = set()
    for raw in re.split(r'[\r\n]+|(?<=[閵嗗偊绱掗敍??閿?])', text):
        segment = re.sub(r'\s+', ' ', str(raw or '')).strip()
        if len(segment) < 12 or segment in seen:
            continue
        seen.add(segment)
        segments.append(segment)
        if len(segments) >= max_segments:
            break

    if not segments:
        compact = re.sub(r'\s+', ' ', text).strip()
        if compact:
            segments.append(compact[:1200])
    return segments


def _normalize_candidate_value(value: str) -> str:
    candidate = _clean_value(value)
    return candidate.strip(",:;，。；？")


def _build_row_anchor_context(row: Dict, template_headers: List[str], skip_col: Optional[int] = None) -> Tuple[str, List[str]]:
    cells = row.get("cells", {}) or {}
    parts: List[str] = []
    values: List[str] = []
    for ci_str, raw_value in cells.items():
        value = _clean_value(raw_value)
        if not value:
            continue
        try:
            ci = int(ci_str)
        except (TypeError, ValueError):
            continue
        if skip_col is not None and ci == skip_col:
            continue
        header = template_headers[ci] if 0 <= ci < len(template_headers) else f"col_{ci}"
        parts.append(f"{header}={value}")
        values.append(value)
    return "；".join(parts[:4]), values


def _score_text_segment_for_gap(segment: str, field_name: str, anchor_values: List[str]) -> float:
    if not segment:
        return 0.0

    score = 0.0
    segment_norm = _normalize_header(segment)
    for value in anchor_values:
        anchor = str(value or "").strip()
        if not anchor:
            continue
        anchor_norm = _normalize_header(anchor)
        if anchor in segment:
            score += 3.0
        elif anchor_norm and anchor_norm in segment_norm:
            score += 2.0

    for keyword in _build_header_keywords(field_name)[:6]:
        keyword_norm = _normalize_header(keyword)
        if keyword_norm and keyword_norm in segment_norm:
            score += 1.25
    if re.search(r'\d', segment):
        score += 0.25
    return score


def _select_relevant_gap_context(
    text_segments: List[str],
    field_name: str,
    anchor_text: str = "",
    anchor_values: Optional[List[str]] = None,
    max_segments: int = 3,
) -> str:
    anchor_values = [str(v or "").strip() for v in (anchor_values or []) if str(v or "").strip()]
    scored: List[Tuple[float, str]] = []
    for segment in text_segments:
        score = _score_text_segment_for_gap(segment, field_name, anchor_values)
        if score <= 0:
            continue
        scored.append((score, segment))

    if not scored and anchor_values:
        for segment in text_segments:
            if any(value in segment for value in anchor_values):
                scored.append((1.0, segment))

    if not scored and not anchor_values:
        for segment in text_segments:
            score = _score_text_segment_for_gap(segment, field_name, [])
            if score > 0:
                scored.append((score, segment))

    scored.sort(key=lambda item: (-item[0], len(item[1])))
    picked: List[str] = []
    seen = set()
    for _, segment in scored:
        if segment in seen:
            continue
        seen.add(segment)
        picked.append(segment)
        if len(picked) >= max_segments:
            break

    if not picked:
        return ""

    if anchor_text:
        return f"{anchor_text}\n" + "\n".join(picked)
    return "\n".join(picked)


def _resolve_llm_candidate_value(
    field_name: str,
    candidates: List[str],
    context_text: str,
    anchor_text: str,
    deadline: float,
) -> str:
    normalized = [_normalize_candidate_value(value) for value in candidates]
    normalized = [value for value in normalized if value]
    if not normalized:
        return ""

    counts: Dict[str, int] = {}
    ordered: List[str] = []
    for value in normalized:
        counts[value] = counts.get(value, 0) + 1
        if value not in ordered:
            ordered.append(value)

    if len(ordered) == 1:
        return ordered[0]

    ranked = sorted(counts.items(), key=lambda item: (-item[1], ordered.index(item[0])))
    if len(ranked) >= 2 and ranked[0][1] > ranked[1][1]:
        return ranked[0][0]

    remaining = deadline - time.time()
    if remaining <= _LLM_GAP_FILL_MIN_REMAINING_SECONDS:
        return ranked[0][0] if ranked else ""

    from services.llm_service import llm_service

    resolved = llm_service.resolve_field_conflict(
        field_name,
        [value for value, _ in ranked[:5]],
        context_text,
        anchor_text=anchor_text,
        timeout_seconds=min(_LLM_GAP_FILL_CALL_TIMEOUT_SECONDS, max(0.5, remaining)),
    )
    resolved = _clean_value(_normalize_candidate_value(resolved))
    if not resolved:
        return ranked[0][0] if ranked else ""
    for candidate, _ in ranked:
        if resolved == candidate or _similarity(resolved, candidate) >= 0.92:
            return candidate
    return ranked[0][0] if ranked else ""


def _extract_number_with_patterns(text: str, patterns: List[str]) -> str:
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return ""


def _extract_city_name(segment: str) -> str:
    m = re.match(
        r'^\s*([\u4e00-\u9fff]{2,8}?)(?:市|区|县)(?:位居|作为|紧随|GDP|总量|人均|排名|\s)',
        segment,
    )
    if not m:
        m = re.match(r'^\s*([\u4e00-\u9fff]{2,8})(?:市|区|县)', segment)
    if not m:
        return ""
    name = m.group(1).strip()
    invalid_tokens = ("其中", "增长", "下降", "排名", "占比", "总量", "情况", "数据", "报告", "说明")
    if any(tok in name for tok in invalid_tokens):
        return ""
    if any(ch.isdigit() for ch in name):
        return ""
    return name


def _looks_like_grouped_city_template(template_headers: List[str]) -> bool:
    headers = [str(h or "").strip() for h in template_headers if str(h or "").strip()]
    if len(headers) < 2:
        return False
    normalized_headers = [_normalize_header(h) for h in headers]
    grouped_tokens = (
        "\u57ce\u5e02", "\u5730\u533a", "\u533a\u57df", "\u540d\u79f0", "\u540d\u5355", "\u6392\u540d",
        "\u4e00\u7ebf", "\u65b0\u4e00\u7ebf", "\u51c6\u4e00\u7ebf", "\u4e8c\u7ebf", "\u4e09\u7ebf", "\u56db\u7ebf", "\u4e94\u7ebf",
        "city", "region", "tier", "ranking",
    )
    metric_tokens = (
        "gdp", "\u4eba\u53e3", "\u6536\u5165", "\u652f\u51fa", "\u9884\u7b97", "\u8d22\u653f", "pm10", "pm25",
        "aqi", "\u4f18\u826f", "\u6bd4\u91cd", "\u5360\u6bd4", "\u540c\u6bd4", "\u589e\u957f", "\u5929\u6570", "\u76d1\u6d4b",
        "\u75c5\u4f8b", "\u6b7b\u4ea1", "\u6e29\u5ea6", "\u7ecf\u5ea6", "\u7eac\u5ea6", "\u6d53\u5ea6",
    )
    label_like_count = sum(
        1 for h in normalized_headers if any(token in h for token in grouped_tokens)
    )
    if label_like_count < max(2, int(len(headers) * 0.6 + 0.999)):
        return False
    if any(any(token in h for token in metric_tokens) for h in normalized_headers):
        return False
    return all(len(h) <= 12 for h in headers)


def _looks_like_air_quality_template(template_headers: List[str]) -> bool:
    headers = [str(h or "").strip() for h in template_headers if str(h or "").strip()]
    if len(headers) < 3:
        return False
    normalized_headers = [_normalize_header(h) for h in headers]
    air_tokens = (
        "aqi",
        "pm10",
        "pm25",
        "绌烘皵璐ㄩ噺",
        "浼樿壇澶╂暟",
        "优良率",
        "污染物",
        "绔欑偣",
        "鐩戞祴",
    )
    hits = sum(1 for header in normalized_headers if any(token in header for token in air_tokens))
    return hits >= 2


def _grouped_header_family(header: str) -> str:
    h_norm = _normalize_header(header)
    if not h_norm:
        return ""
    for token, family in _GROUPED_HEADER_FAMILY_TOKENS:
        if token in h_norm:
            return family
    return ""


def _detect_group_family_hint(*texts: str) -> str:
    combined = "".join(str(text or "") for text in texts)
    if not combined:
        return ""

    normalized = combined
    replacements = (
        ("\u51c6\u4e00\u6863", "\u51c6\u4e00\u7ebf"),
        ("\u51c6\u4e00\u7ea7", "\u51c6\u4e00\u7ebf"),
        ("\u4e00\u6863", "\u4e00\u7ebf"),
        ("1\u7ebf", "\u4e00\u7ebf"),
        ("\u53bf\u57ce", "\u53bf\u57ce\u5e02"),
        ("\u53bf\u5e02", "\u53bf\u57ce\u5e02"),
    )
    for src, dst in replacements:
        normalized = normalized.replace(src, dst)
    normalized = re.sub(r"[^\u4e00-\u9fff0-9]", "", normalized)

    if "\u65b0\u4e00\u7ebf" in normalized:
        return "new_tier1"
    if "\u51c6\u4e00\u7ebf" in normalized:
        return "quasi_tier1"
    if "\u4e00\u7ebf" in normalized:
        return "tier1"
    if "\u4e8c\u7ebf" in normalized:
        return "tier2"
    if "\u4e09\u7ebf" in normalized:
        return "tier3"
    if "\u56db\u7ebf" in normalized:
        return "tier4"
    if "\u4e94\u7ebf" in normalized:
        return "tier5"
    if "\u516d\u7ebf" in normalized:
        return "tier6"
    return ""


def _grouped_headers_cover_total_population(template_headers: List[str]) -> bool:
    families = [_grouped_header_family(header) for header in template_headers]
    return any(family in {"tier4", "tier5", "tier6"} for family in families)


def _build_output_filename(template_filename: str) -> str:
    safe_name = Path(str(template_filename or "template.xlsx")).name or "template.xlsx"
    return f"filled_{time.time_ns()}_{uuid4().hex[:8]}_{safe_name}"


class TableFillGuardError(RuntimeError):
    """Raised when a fill result should not be treated as successful."""

    def __init__(
        self,
        message: str,
        *,
        error_stage: str = "fill_validation",
        fill_result: Optional[Dict[str, Any]] = None,
        coverage_summary: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.error_stage = error_stage
        self.fill_result = fill_result or {}
        self.coverage_summary = coverage_summary or {}


def _json_doc_ids(doc_ids: Optional[List[int]]) -> str:
    normalized: List[int] = []
    for doc_id in doc_ids or []:
        try:
            normalized.append(int(doc_id))
        except (TypeError, ValueError):
            continue
    return json.dumps(normalized, ensure_ascii=False)


def _build_fill_coverage_summary(fill_result: Dict[str, Any]) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        "sheet_count": len(fill_result.get("sheets", []) or []),
        "warning_count": len(fill_result.get("warnings", []) or []),
        "sheets": [],
    }

    for sheet in fill_result.get("sheets", []) or []:
        sheet_summary = {
            "sheet_name": str(sheet.get("sheet_name", "") or ""),
            "orientation": str(sheet.get("orientation", "") or ""),
            "filled_row_count": len(sheet.get("filled_rows", []) or []),
            "filled_cell_count": len(sheet.get("filled_cells", []) or []),
            "required": bool(sheet.get("required", True)),
        }
        coverage = sheet.get("coverage_summary")
        if isinstance(coverage, dict):
            sheet_summary["coverage_summary"] = coverage
        summary["sheets"].append(sheet_summary)

    blocking = next(
        (
            warning
            for warning in (fill_result.get("warnings", []) or [])
            if str(warning.get("code", "") or "") in {"low_coverage_generated", "fill_validation_failed", "schema_alignment_failed", "structured_low_coverage_generated"}
        ),
        None,
    )
    if blocking:
        summary["blocking_warning"] = {
            "code": str(blocking.get("code", "") or ""),
            "message": str(blocking.get("message", "") or ""),
            "required": bool(blocking.get("required", True)),
        }
        for key in ("matched_columns", "fillable_columns", "missing_columns", "missing_ratio", "missing_field_names"):
            if key in blocking:
                summary["blocking_warning"][key] = blocking.get(key)
    return summary


def _add_fill_operation_log(
    db: Session,
    event_type: str,
    template_filename: str,
    detail: str,
    *,
    status: str = "success",
    result_count: int = 0,
    duration: float = 0.0,
) -> None:
    db.add(
        OperationLog(
            event_type=event_type,
            document_id=None,
            document_name=template_filename,
            detail=detail[:1000],
            result_count=int(result_count or 0),
            duration=float(duration or 0.0),
            status=status,
        )
    )
    db.commit()


def _start_fill_record(
    db: Session,
    template_filename: str,
    source_doc_ids: Optional[List[int]],
) -> TableFillRecord:
    record = TableFillRecord(
        template_filename=template_filename,
        output_filename="",
        output_path="",
        fill_data={"sheets": [], "warnings": []},
        source_doc_ids=_json_doc_ids(source_doc_ids),
        error_stage="",
        error_message="",
        coverage_summary={},
        response_time=0.0,
        status="filling",
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def _complete_fill_record(
    db: Session,
    record: TableFillRecord,
    *,
    output_filename: str,
    output_path: str,
    fill_result: Dict[str, Any],
    response_time: float,
) -> None:
    record.output_filename = output_filename
    record.output_path = output_path
    record.fill_data = fill_result
    record.coverage_summary = _build_fill_coverage_summary(fill_result)
    record.response_time = round(response_time, 2)
    record.error_stage = ""
    record.error_message = ""
    record.status = "completed"
    db.commit()
    db.refresh(record)


def _fail_fill_record(
    db: Session,
    record: Optional[TableFillRecord],
    *,
    error_stage: str,
    error_message: str,
    fill_result: Optional[Dict[str, Any]] = None,
    coverage_summary: Optional[Dict[str, Any]] = None,
    response_time: float = 0.0,
) -> None:
    if not record:
        return

    record.fill_data = fill_result or record.fill_data or {"sheets": [], "warnings": []}
    record.coverage_summary = coverage_summary or _build_fill_coverage_summary(record.fill_data or {"sheets": [], "warnings": []})
    record.response_time = round(response_time, 2)
    record.error_stage = str(error_stage or "").strip()
    record.error_message = str(error_message or "").strip()[:1000]
    record.status = "error"
    db.commit()


def _build_grouped_ocr_lines(ocr_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    usable = []
    for item in ocr_items or []:
        text = str(item.get("text", "") or "").strip()
        x1 = float(item.get("x1", 0.0) or 0.0)
        x2 = float(item.get("x2", 0.0) or 0.0)
        y1 = float(item.get("y1", 0.0) or 0.0)
        y2 = float(item.get("y2", 0.0) or 0.0)
        if not text or x2 <= x1 or y2 <= y1:
            continue
        if "GYBRAND" in text.upper():
            continue
        if not re.search(r'[\u4e00-\u9fff0-9]', text):
            continue
        usable.append({
            "text": text,
            "x1": x1,
            "x2": x2,
            "y1": y1,
            "y2": y2,
            "x_center": float(item.get("x_center", (x1 + x2) / 2.0) or 0.0),
            "y_center": float(item.get("y_center", (y1 + y2) / 2.0) or 0.0),
            "height": float(item.get("height", max(y2 - y1, 1.0)) or 1.0),
        })

    if not usable:
        return []

    usable.sort(key=lambda it: (it["y_center"], it["x1"]))
    heights = sorted(it["height"] for it in usable if it["height"] > 0)
    median_height = heights[len(heights) // 2] if heights else 12.0
    y_thresh = max(8.0, min(20.0, median_height * 0.8))

    line_groups: List[List[Dict[str, Any]]] = []
    current_line = [usable[0]]
    current_y = usable[0]["y_center"]
    for item in usable[1:]:
        if abs(item["y_center"] - current_y) <= y_thresh:
            current_line.append(item)
            current_y = (current_y * (len(current_line) - 1) + item["y_center"]) / len(current_line)
        else:
            line_groups.append(sorted(current_line, key=lambda it: it["x1"]))
            current_line = [item]
            current_y = item["y_center"]
    if current_line:
        line_groups.append(sorted(current_line, key=lambda it: it["x1"]))

    lines: List[Dict[str, Any]] = []
    for idx, line_items in enumerate(line_groups):
        text_parts: List[str] = []
        last_x2 = None
        for item in line_items:
            if last_x2 is not None and item["x1"] - last_x2 > max(10.0, item["height"] * 0.9):
                text_parts.append(" ")
            text_parts.append(item["text"].strip())
            last_x2 = item["x2"]

        line_text = "".join(text_parts).strip()
        if not line_text:
            continue

        lines.append({
            "index": idx,
            "text": line_text,
            "y": sum(it["y_center"] for it in line_items) / len(line_items),
        })

    return lines


def _split_city_names_from_text(text: str) -> List[str]:
    raw = str(text or "")
    raw = raw.replace("GYBRAND", " ").replace("GyBrand", " ")
    raw = re.sub(r'INDEX\s*\(\d{4}\)', ' ', raw, flags=re.IGNORECASE)
    chunks = [p for p in re.split(r'[\s,閿涘被鈧?|]+', raw) if p and p.strip()]
    invalid_tokens = (
        "\u4e2d\u56fd", "\u767e\u5f3a", "\u540d\u5355", "\u6392\u540d", "\u6307\u6570", "\u5e74\u5ea6", "\u77e5\u4e4e", "\u516c\u5f00", "\u7814\u7a76", "\u57ce\u5e02", "\u53bf\u57ce",
        "\u53bf\u5e02", "\u51c6\u4e00\u7ebf", "\u51c6\u4e00\u6863", "\u4e8c\u7ebf", "\u4e09\u7ebf", "\u56db\u7ebf", "\u4e94\u7ebf", "\u4e00", "\u8bf4\u660e", "\u6ce8", "\u54c1\u724c",
    )

    names: List[str] = []
    for chunk in chunks:
        clean = re.sub(r'[^\u4e00-\u9fff]', '', chunk)
        if not clean:
            continue
        for alias, canonical in _CITY_OCR_ALIAS_MAP.items():
            clean = clean.replace(alias, canonical)

        i = 0
        remainder = ""
        while i < len(clean):
            matched = ""
            for city in _CITY_NAME_SORTED:
                if clean.startswith(city, i):
                    matched = city
                    break

            if matched:
                remainder = ""
                names.append(matched)
                i += len(matched)
                continue

            remainder += clean[i]
            i += 1

    deduped: List[str] = []
    seen = set()
    for name in names:
        if not name or any(ch.isdigit() for ch in name):
            continue
        if any(tok in name for tok in invalid_tokens):
            continue
        if name in seen:
            continue
        seen.add(name)
        deduped.append(name)
    return deduped


def _anchor_residue_from_line(text: str) -> str:
    clean = str(text or "")
    clean = clean.replace("GYBRAND", " ").replace("GyBrand", " ")
    clean = re.sub(r'INDEX\s*\(\d{4}\)', ' ', clean, flags=re.IGNORECASE)
    for city in _CITY_NAME_SORTED:
        clean = clean.replace(city, " ")
    clean = clean.replace("\u51c6\u4e00\u6863", "\u51c6\u4e00\u7ebf")
    clean = clean.replace("\u4e00\u6863", "\u4e00\u7ebf")
    clean = clean.replace("\u53bf\u57ce", "\u53bf\u57ce\u5e02")
    clean = clean.replace("\u53bf\u5e02", "\u53bf\u57ce\u5e02")
    clean = re.sub(r'[^\u4e00-\u9fff0-9\u4e2a\uff08\uff09\(\)\[\]]', '', clean)
    clean = clean.replace("[", "").replace("]", "")
    clean = re.sub(r'(\u4e2d\u56fd\u767e\u5f3a\u57ce\u5e02\u540d\u5355|\u5e74\u5ea6|\u77e5\u4e4e|\u516c\u5f00|\u7814\u7a76|\u6a21\u578b|\u540d\u5355|\u6307\u6570)', '', clean)
    return clean.strip()


def _group_header_score(line_text: str, residue: str, header: str) -> float:
    header_text = str(header or "").strip()
    header_core = re.sub(r'(\u57ce\u5e02|\u5730\u533a|\u533a\u57df|\u7c7b\u522b|\u540d\u5355|\u699c\u5355)$', '', header_text)
    target_family = _grouped_header_family(header_text)
    residue_family = _detect_group_family_hint(residue, line_text)

    score = 0.0
    if residue:
        score = max(score, _similarity(residue, header_text))
        if header_core:
            score = max(score, _similarity(residue, header_core))
    if line_text:
        score = max(score, _similarity(line_text, header_text))
        if header_core:
            score = max(score, _similarity(line_text, header_core))

    if target_family and residue_family:
        if target_family == residue_family:
            score += 1.15
        else:
            score -= 0.85

    if re.search(r'\d+\s*\u4e2a', residue):
        score = max(score, 0.42)
    if residue_family == "quasi_tier1" and target_family == "quasi_tier1":
        score += 0.25
    elif "\u51c6" in residue and "\u51c6" in header_text:
        score += 0.12
    if not residue_family and residue in {"\u53bf\u57ce\u5e02", "\u57ce\u5e02", "\u5e02"}:
        score = min(score, 0.18)
    elif "\u7ebf" in residue and "\u7ebf" in header_text:
        score += 0.12
    if "\u57ce" in residue and "\u57ce\u5e02" in header_text:
        score += 0.08
    if "\u5e02" in residue and "\u5e02" in header_text:
        score += 0.05

    for ordinal in ("\u4e00", "\u4e8c", "\u4e09", "\u56db", "\u4e94"):
        if ordinal in header_text and ordinal in residue:
            score += 0.12

    return score


def _select_group_anchor_lines(lines: List[Dict[str, Any]], template_headers: List[str]) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for line in lines:
        residue = _anchor_residue_from_line(line["text"])
        if not residue:
            continue

        family_hint = _detect_group_family_hint(residue, line["text"])
        scores = [_group_header_score(line["text"], residue, header) for header in template_headers]
        plausible = max(scores, default=0.0) >= 0.35 or re.search(r'\d+\s*\u4e2a', residue) or bool(family_hint)
        if not plausible:
            continue

        candidates.append({
            **line,
            "residue": residue,
            "family_hint": family_hint,
            "scores": scores,
            "count": int(re.search(r'(\d{1,3})\s*\u4e2a', residue).group(1)) if re.search(r'(\d{1,3})\s*\u4e2a', residue) else None,
        })

    if len(candidates) < len(template_headers):
        return []

    num_headers = len(template_headers)
    num_candidates = len(candidates)
    neg_inf = -10**9
    dp = [[neg_inf for _ in range(num_candidates)] for _ in range(num_headers)]
    prev = [[-1 for _ in range(num_candidates)] for _ in range(num_headers)]

    for i in range(num_candidates):
        dp[0][i] = candidates[i]["scores"][0]

    for hi in range(1, num_headers):
        for ci in range(hi, num_candidates):
            best_prev_score = neg_inf
            best_prev_idx = -1
            for pi in range(hi - 1, ci):
                prev_score = dp[hi - 1][pi]
                if prev_score > best_prev_score:
                    best_prev_score = prev_score
                    best_prev_idx = pi
            if best_prev_idx >= 0:
                dp[hi][ci] = best_prev_score + candidates[ci]["scores"][hi]
                prev[hi][ci] = best_prev_idx

    best_last_idx = max(range(num_headers - 1, num_candidates), key=lambda idx: dp[num_headers - 1][idx], default=-1)
    if best_last_idx < 0:
        return []

    best_score = dp[num_headers - 1][best_last_idx]
    if best_score < num_headers * 0.32:
        return []

    picked = [best_last_idx]
    for hi in range(num_headers - 1, 0, -1):
        picked.append(prev[hi][picked[-1]])
    picked.reverse()
    selected = [candidates[idx] for idx in picked]

    semantic_coverage = 0.0
    for anchor, header in zip(selected, template_headers):
        target_family = _grouped_header_family(header)
        hint_family = anchor.get("family_hint") or ""
        if target_family and hint_family and target_family == hint_family:
            semantic_coverage += 1.0
        elif anchor.get("count") is not None:
            semantic_coverage += 0.45
        elif anchor["scores"][template_headers.index(header)] >= 0.5:
            semantic_coverage += 0.25

    if semantic_coverage < max(1.25, len(template_headers) * 0.45):
        return []
    return selected


def _build_grouped_name_seed_sequence(lines: List[Dict[str, Any]]) -> Tuple[List[str], List[Dict[str, Any]]]:
    ordered_names: List[str] = []
    seeds: List[Dict[str, Any]] = []
    for line in lines:
        names = _split_city_names_from_text(line.get("text", ""))
        if not names:
            continue
        start = len(ordered_names)
        ordered_names.extend(names)
        residue = _anchor_residue_from_line(line.get("text", ""))
        count_match = re.search(r'(\d{1,3})\s*\u4e2a', residue)
        if count_match:
            seeds.append({
                "line": int(line.get("index", 0) or 0),
                "start": start,
                "end": len(ordered_names),
                "count": int(count_match.group(1)),
            })
    return ordered_names, seeds


def _extract_grouped_city_rows_by_count_seeds(
    lines: List[Dict[str, Any]],
    template_headers: List[str],
    max_rows: Optional[int] = None,
) -> List[Dict]:
    ordered_names, seeds = _build_grouped_name_seed_sequence(lines)
    if not ordered_names or not seeds:
        return []

    target_groups = len(template_headers)
    grouped_names: List[List[str]] = []
    cursor = 0
    seed_idx = 0

    first_seed = seeds[0]
    if first_seed["line"] <= 3 and first_seed["count"] <= 8 and first_seed["end"] >= first_seed["count"]:
        grouped_names.append(ordered_names[first_seed["end"] - first_seed["count"]: first_seed["end"]])
        cursor = first_seed["end"]
        seed_idx = 1

    while seed_idx < len(seeds) and len(grouped_names) < target_groups:
        seed = seeds[seed_idx]
        if seed["start"] < cursor:
            seed_idx += 1
            continue

        remaining_seed_count = max(0, len(seeds) - seed_idx)
        groups_remaining = target_groups - len(grouped_names)
        prefix = ordered_names[cursor:seed["start"]]
        if prefix and groups_remaining > remaining_seed_count:
            grouped_names.append(prefix)
            cursor = seed["start"]
            groups_remaining -= 1

        if groups_remaining <= 0:
            break

        count = max(1, int(seed["count"]))
        merge_prefix_into_seed = bool(prefix) and groups_remaining <= remaining_seed_count
        seed_start = cursor if merge_prefix_into_seed else max(cursor, seed["start"])
        grouped_names.append(ordered_names[seed_start: seed_start + count])
        cursor = seed_start + count
        seed_idx += 1

    if len(grouped_names) < target_groups and cursor < len(ordered_names):
        grouped_names.append(ordered_names[cursor:])

    if len(grouped_names) < target_groups:
        return []

    grouped_names = grouped_names[:target_groups]
    cleaned_groups: List[List[str]] = []
    for names in grouped_names:
        deduped: List[str] = []
        seen = set()
        for name in names:
            clean = str(name or "").strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            deduped.append(clean)
        cleaned_groups.append(deduped)

    row_count = max((len(names) for names in cleaned_groups), default=0)
    if max_rows is not None:
        row_count = min(row_count, max_rows)

    rows: List[Dict] = []
    for row_idx in range(row_count):
        cells: Dict[str, str] = {}
        for col_idx, names in enumerate(cleaned_groups):
            if row_idx < len(names):
                cells[str(col_idx)] = names[row_idx]
        if cells:
            rows.append({"row_index": row_idx, "cells": cells})
    return rows


def _grouped_row_sizes(rows: List[Dict], num_groups: int) -> List[int]:
    """Return the number of cities in each group column."""
    counts = [0] * num_groups
    for row in rows:
        for col, _val in row.get("cells", {}).items():
            ci = int(col)
            if 0 <= ci < num_groups:
                counts[ci] += 1
    return counts


def _score_grouped_candidate_rows(rows: List[Dict], template_headers: List[str]) -> float:
    if not rows or not template_headers:
        return -1e9

    num_groups = len(template_headers)
    sizes = _grouped_row_sizes(rows, num_groups)
    families = [_grouped_header_family(header) for header in template_headers]
    non_zero = [size for size in sizes if size > 0]
    filled_groups = sum(1 for size in sizes if size > 0)
    score = _rows_score(rows) + filled_groups * 4.0

    if filled_groups < max(2, min(num_groups, 2)):
        score -= 50.0

    dense_first_rows = sum(1 for row in rows[:4] if len(row.get("cells", {})) >= max(2, min(num_groups, 2)))
    score += dense_first_rows * 1.5

    if "quasi_tier1" in families:
        quasi_index = families.index("quasi_tier1")
        if sizes[quasi_index] <= 0:
            score -= 45.0

    for idx in range(1, num_groups):
        prev = sizes[idx - 1]
        curr = sizes[idx]
        if prev > 0 and curr > 0 and curr < prev:
            score -= min(60.0, float(prev - curr) * 4.0)

    if non_zero:
        min_size = min(non_zero)
        max_size = max(non_zero)
        if len(rows) > 8 and max_size > max(1, min_size) * 5:
            score -= min(40.0, float(max_size - max(1, min_size) * 5) * 0.6)

    return score


def _score_grouped_seed_alignment(
    rows: List[Dict],
    template_headers: List[str],
    ordered_names: List[str],
    seeds: List[Dict[str, Any]],
) -> float:
    if not rows or not template_headers or not ordered_names or not seeds:
        return 0.0

    sizes = _grouped_row_sizes(rows, len(template_headers))
    group_starts: List[int] = []
    cursor = 0
    for size in sizes:
        group_starts.append(cursor)
        cursor += max(size, 0)

    if not group_starts:
        return 0.0

    score = 0.0
    for seed in seeds:
        count = int(seed.get("count") or 0)
        if count <= 0:
            continue
        target_start = int(seed.get("start", 0) or 0)
        if seed.get("line", 99) <= 3 and count <= 8 and int(seed.get("end", 0) or 0) >= count:
            target_start = max(0, int(seed.get("end", 0) or 0) - count)
        nearest = min(abs(start - target_start) for start in group_starts)
        score += max(0.0, 8.0 - min(float(nearest), 8.0))

    return score


def _grouped_candidate_is_confident(rows: List[Dict], template_headers: List[str]) -> bool:
    if not rows or not template_headers:
        return False

    sizes = _grouped_row_sizes(rows, len(template_headers))
    non_zero = [size for size in sizes if size > 0]
    if len(non_zero) < max(2, min(len(template_headers), 2)):
        return False

    families = [_grouped_header_family(header) for header in template_headers]
    if "quasi_tier1" in families:
        quasi_index = families.index("quasi_tier1")
        if sizes[quasi_index] <= 0:
            return False

    for idx in range(1, len(sizes)):
        prev = sizes[idx - 1]
        curr = sizes[idx]
        if prev > 0 and curr > 0 and curr < prev:
            return False

    return _score_grouped_candidate_rows(rows, template_headers) > 0


def _collect_grouped_city_pool(lines: List[Dict[str, Any]]) -> List[str]:
    ordered_names: List[str] = []
    seen = set()
    for line in lines:
        for name in _split_city_names_from_text(line.get("text", "")):
            if name in seen:
                continue
            seen.add(name)
            ordered_names.append(name)
    return ordered_names


def _grouped_rows_to_header_groups(rows: List[Dict], template_headers: List[str]) -> Dict[str, List[str]]:
    groups: Dict[str, List[str]] = {header: [] for header in template_headers}
    for row in rows:
        cells = row.get("cells", {}) or {}
        for col_idx, header in enumerate(template_headers):
            value = _clean_value(cells.get(str(col_idx), ""))
            if value:
                groups.setdefault(header, []).append(value)
    return {header: values for header, values in groups.items() if values}


def _build_grouped_rows_from_header_groups(
    header_groups: Dict[str, List[str]],
    template_headers: List[str],
    city_pool: List[str],
    max_rows: Optional[int] = None,
) -> List[Dict]:
    if not header_groups or not template_headers or not city_pool:
        return []

    city_pool_set = set(city_pool)
    used = set()
    normalized_groups: List[List[str]] = []
    for header in template_headers:
        values = header_groups.get(header, []) or []
        cleaned_values: List[str] = []
        for value in values:
            city = str(value or "").strip()
            if not city or city not in city_pool_set or city in used:
                continue
            used.add(city)
            cleaned_values.append(city)
        normalized_groups.append(cleaned_values)

    row_count = max((len(group) for group in normalized_groups), default=0)
    if max_rows is not None:
        row_count = min(row_count, max_rows)

    rows: List[Dict] = []
    for row_idx in range(row_count):
        cells: Dict[str, str] = {}
        for col_idx, names in enumerate(normalized_groups):
            if row_idx < len(names):
                cells[str(col_idx)] = names[row_idx]
        if cells:
            rows.append({"row_index": row_idx, "cells": cells})
    return rows


def _should_try_llm_grouped_regroup(
    lines: List[Dict[str, Any]],
    template_headers: List[str],
    structural_rows: List[Dict],
) -> bool:
    if not lines or not template_headers:
        return False
    if _grouped_candidate_is_confident(structural_rows, template_headers):
        return False

    city_pool = _collect_grouped_city_pool(lines)
    if len(city_pool) < max(8, len(template_headers) * 2):
        return False
    if len(lines) > 40:
        return False
    return True


def _llm_regroup_cities(
    lines: List[Dict],
    template_headers: List[str],
    structural_rows: List[Dict],
    max_rows: Optional[int] = None,
) -> List[Dict]:
    """Use a constrained LLM regroup only for low-confidence grouped OCR results."""
    if not _should_try_llm_grouped_regroup(lines, template_headers, structural_rows):
        rows = list(structural_rows)
        if max_rows is not None:
            return rows[:max_rows]
        return rows

    from services.llm_service import llm_service

    city_pool = _collect_grouped_city_pool(lines)
    if not city_pool:
        rows = list(structural_rows)
        if max_rows is not None:
            return rows[:max_rows]
        return rows

    line_texts = [str(line.get("text", "") or "").strip() for line in lines if str(line.get("text", "") or "").strip()]
    structural_hint = _grouped_rows_to_header_groups(structural_rows, template_headers)
    llm_groups = llm_service.regroup_grouped_city_lines(
        line_texts,
        template_headers,
        city_pool,
        structural_hint=structural_hint,
        timeout_seconds=_LLM_GROUPED_REGROUP_CALL_TIMEOUT_SECONDS,
    )
    llm_rows = _build_grouped_rows_from_header_groups(
        llm_groups,
        template_headers,
        city_pool,
        max_rows=max_rows,
    )
    if llm_rows:
        return llm_rows

    rows = list(structural_rows)
    if max_rows is not None:
        return rows[:max_rows]
    return rows

def _extract_grouped_city_rows_from_ocr_items(
    ocr_items: List[Dict[str, Any]],
    template_headers: List[str],
    max_rows: Optional[int] = None,
    allow_llm_fallback: bool = True,
) -> List[Dict]:
    if not ocr_items or not _looks_like_grouped_city_template(template_headers):
        return []

    lines = _build_grouped_ocr_lines(ocr_items)
    if len(lines) < len(template_headers):
        return []

    anchors = _select_group_anchor_lines(lines, template_headers)
    if len(anchors) != len(template_headers):
        anchor_rows: List[Dict] = []
        flat_rows: List[Dict] = []
    else:
        anchor_positions = [anchor["index"] for anchor in anchors]
        grouped_names: List[List[str]] = [[] for _ in template_headers]

        # Collect counts by scanning each anchor's own line AND 鍗? nearby
        # lines.  This preserves the anchor-to-count spatial relationship
        # (no ascending-sort assumption) while tolerating OCR putting the
        # "N娑? label on an adjacent line.
        group_limits: List[Optional[int]] = [None] * len(template_headers)
        for gi, anchor in enumerate(anchors):
            if anchor.get("count") is not None:
                group_limits[gi] = anchor["count"]
                continue
            anchor_idx = anchor["index"]
            for line in lines:
                if abs(line["index"] - anchor_idx) <= 1:
                    residue = _anchor_residue_from_line(line["text"])
                    cm = re.search(r'(\d{1,3})\s*\u4e2a', residue)
                    if cm:
                        group_limits[gi] = int(cm.group(1))
                        break

        # ---- Flat-sequence candidate (when counts are available) ------
        # Build a second candidate grouping using a flat name list + counts.
        # This helps when OCR line merging makes the ordered-range spatial
        # assignment unreliable.  The flat candidate competes on score; it
        # does NOT unconditionally override the ordered-range result.
        flat_rows: List[Dict] = []
        known_count = sum(1 for lim in group_limits if isinstance(lim, int) and lim > 0)
        if known_count >= 2:
            all_names: List[str] = []
            seen_flat: set = set()
            for line in lines:
                for name in _split_city_names_from_text(line["text"]):
                    if name not in seen_flat:
                        seen_flat.add(name)
                        all_names.append(name)

            if all_names:
                known_limits = [lim for lim in group_limits if isinstance(lim, int) and lim > 0]
                known_sum = sum(known_limits)
                none_indices = [gi for gi, lim in enumerate(group_limits) if lim is None]

                # Only use the grand-total hint when the template itself
                # reaches lower tiers. Otherwise a "閻ф儳宸? hint would leak
                # 閸?娴滄梻鍤庨崺搴＄ into a four-column template.
                inferred_total = None
                full_text = ' '.join(line.get("text", "") for line in lines)
                if _grouped_headers_cover_total_population(template_headers):
                    tm = re.search(r'(\d{2,3})\u5f3a', full_text)
                    if tm:
                        inferred_total = int(tm.group(1))
                    elif '\u767e\u5f3a' in full_text:
                        inferred_total = 100

                effective_limits = list(group_limits)
                if inferred_total and none_indices:
                    unknown_total = max(0, inferred_total - known_sum)
                    per_unknown = unknown_total // max(len(none_indices), 1)
                    leftover = unknown_total - per_unknown * len(none_indices)
                    for idx, gi in enumerate(none_indices):
                        effective_limits[gi] = per_unknown + (1 if idx < leftover else 0)
                else:
                    # Fallback: use ordered-range city count per unknown group
                    for gi in none_indices:
                        range_start = anchor_positions[gi]
                        range_end = anchor_positions[gi + 1] if gi + 1 < len(anchor_positions) else len(lines)
                        range_count = 0
                        for line in lines:
                            if range_start <= line["index"] < range_end:
                                range_count += len(_split_city_names_from_text(line["text"]))
                        effective_limits[gi] = max(1, range_count)

                effective_total = sum(effective_limits)
                trimmed = all_names[:effective_total]

                flat_grouped: List[List[str]] = [[] for _ in template_headers]
                cursor = 0
                for gi, limit in enumerate(effective_limits):
                    flat_grouped[gi] = trimmed[cursor:cursor + limit]
                    cursor += limit

                row_count_f = max((len(g) for g in flat_grouped), default=0)
                if max_rows is not None:
                    row_count_f = min(row_count_f, max_rows)
                for row_idx in range(row_count_f):
                    cells: Dict[str, str] = {}
                    for col_idx, names in enumerate(flat_grouped):
                        if row_idx < len(names):
                            cells[str(col_idx)] = names[row_idx]
                    if cells:
                        flat_rows.append({"row_index": row_idx, "cells": cells})

        for line in lines:
            names = _split_city_names_from_text(line["text"])
            if not names:
                continue

            # Ordered-range assignment: each anchor "owns" lines from itself
            # to the next anchor (exclusive).  Lines before the first anchor
            # belong to group 0.
            line_idx = line["index"]
            best_group = 0
            for gi in range(len(anchor_positions) - 1, -1, -1):
                if line_idx >= anchor_positions[gi]:
                    best_group = gi
                    break

            grouped_names[best_group].extend(names)

        cleaned_groups: List[List[str]] = []
        for gi, names in enumerate(grouped_names):
            deduped: List[str] = []
            seen = set()
            for name in names:
                if name in seen:
                    continue
                seen.add(name)
                deduped.append(name)

            limit = group_limits[gi]
            if isinstance(limit, int) and limit > 0 and len(deduped) > limit:
                deduped = deduped[:limit]
            cleaned_groups.append(deduped)

        # If a counted group is short, borrow from the next group.
        for gi, limit in enumerate(group_limits):
            if not isinstance(limit, int) or limit <= 0 or gi + 1 >= len(cleaned_groups):
                continue
            current = cleaned_groups[gi]
            if len(current) >= limit:
                continue
            donor = cleaned_groups[gi + 1]
            donor_limit = group_limits[gi + 1]
            deficit = limit - len(current)
            if deficit <= 0 or not donor:
                continue
            movable = len(donor) if donor_limit is None else max(0, len(donor) - donor_limit)
            if movable <= 0:
                continue
            move_count = min(deficit, movable)
            cleaned_groups[gi].extend(donor[:move_count])
            cleaned_groups[gi + 1] = donor[move_count:]

        # Push-down: if a group exceeds its count limit, push excess down.
        for gi, limit in enumerate(group_limits):
            if not isinstance(limit, int) or limit <= 0 or gi + 1 >= len(cleaned_groups):
                continue
            current = cleaned_groups[gi]
            if len(current) <= limit:
                continue
            overflow = current[limit:]
            cleaned_groups[gi] = current[:limit]
            cleaned_groups[gi + 1] = overflow + cleaned_groups[gi + 1]

        non_empty_groups = sum(1 for names in cleaned_groups if names)
        total_names = sum(len(names) for names in cleaned_groups)
        if non_empty_groups < 2 or total_names < len(template_headers) * 2:
            anchor_rows = []
        else:
            row_count = max((len(names) for names in cleaned_groups), default=0)
            if max_rows is not None:
                row_count = min(row_count, max_rows)

            anchor_rows = []
            for row_idx in range(row_count):
                cells: Dict[str, str] = {}
                for col_idx, names in enumerate(cleaned_groups):
                    if row_idx < len(names):
                        cells[str(col_idx)] = names[row_idx]
                if cells:
                    anchor_rows.append({"row_index": row_idx, "cells": cells})

    count_seed_rows = _extract_grouped_city_rows_by_count_seeds(lines, template_headers, max_rows=max_rows)
    ordered_names, seeds = _build_grouped_name_seed_sequence(lines)

    # Pick the best among three candidates: anchor_rows, count_seed_rows, flat_rows.
    candidates = [
        ("anchor", anchor_rows),
        ("count_seed", count_seed_rows),
        ("flat", flat_rows),
    ]
    scored_candidates = []
    for label, candidate_rows in candidates:
        total_score = _score_grouped_candidate_rows(candidate_rows, template_headers)
        total_score += _score_grouped_seed_alignment(candidate_rows, template_headers, ordered_names, seeds)
        scored_candidates.append((label, candidate_rows, total_score))
    best_label, best_rows, best_score = max(scored_candidates, key=lambda c: c[2])

    # ---- LLM fallback for low-quality results -------------------------
    # When the best structural result is poor (few rows, or very uneven
    # group sizes suggesting misclassification), call DeepSeek to re-group.
    if best_score > 0:
        group_sizes = _grouped_row_sizes(best_rows, len(template_headers))
        max_size = max(group_sizes) if group_sizes else 0
        min_size = min(group_sizes) if group_sizes else 0
        quality_ok = _grouped_candidate_is_confident(best_rows, template_headers)
    else:
        quality_ok = False

    if allow_llm_fallback and not quality_ok and lines:
        llm_rows = _llm_regroup_cities(lines, template_headers, best_rows, max_rows)
        llm_score = _score_grouped_candidate_rows(llm_rows, template_headers)
        llm_score += _score_grouped_seed_alignment(llm_rows, template_headers, ordered_names, seeds)
        if llm_score > 0:
            llm_sizes = _grouped_row_sizes(llm_rows, len(template_headers))
            llm_max = max(llm_sizes) if llm_sizes else 0
            llm_min = min(llm_sizes) if llm_sizes else 0
            llm_ratio = llm_max / max(llm_min, 1)
            best_ratio = max_size / max(min_size, 1)
            # Accept LLM if: it beats score, OR it is more balanced
            # (lower max/min ratio) with comparable coverage (within 20%).
            improved = (llm_ratio < best_ratio) and llm_min >= 1
            if llm_score > best_score or (improved and llm_score >= best_score * 0.80):
                logger.info(
                    f"LLM regroup accepted: sizes={llm_sizes} (ratio {llm_ratio:.1f}) "
                    f"vs structural sizes={group_sizes} (ratio {best_ratio:.1f}), "
                    f"score {llm_score} vs {best_score}"
                )
                best_rows = llm_rows

    return best_rows


def _extract_grouped_rows_from_images(
    db: Session,
    template_headers: List[str],
    doc_ids: list = None,
    max_rows: Optional[int] = None,
) -> List[Dict]:
    if not _looks_like_grouped_city_template(template_headers):
        return []

    def _grouped_header_family(header: str) -> str:
        h_norm = _normalize_header(header)
        if not h_norm:
            return ""
        ordered = (
            ("\u65b0\u4e00\u7ebf", "new_tier1"),
            ("\u51c6\u4e00\u7ebf", "quasi_tier1"),
            ("\u4e00\u7ebf", "tier1"),
            ("\u4e8c\u7ebf", "tier2"),
            ("\u4e09\u7ebf", "tier3"),
            ("\u56db\u7ebf", "tier4"),
            ("\u4e94\u7ebf", "tier5"),
            ("\u516d\u7ebf", "tier6"),
        )
        for token, family in ordered:
            if token in h_norm:
                return family
        return ""

    def _extract_grouped_rows_from_structured_table(table: Dict[str, Any]) -> Tuple[List[Dict], int]:
        headers = [str(h or "").strip() for h in table.get("headers", []) or []]
        rows = table.get("rows", []) or []
        if not headers or not rows:
            return [], 0

        source_index_by_family: Dict[str, int] = {}
        for idx, header in enumerate(headers):
            family = _grouped_header_family(header)
            if family and family not in source_index_by_family:
                source_index_by_family[family] = idx

        mapped_cols: Dict[int, int] = {}
        for target_idx, header in enumerate(template_headers):
            family = _grouped_header_family(header)
            if family and family in source_index_by_family:
                mapped_cols[target_idx] = source_index_by_family[family]

        if len(mapped_cols) < max(2, min(len(template_headers), 2)):
            return [], 0

        built_rows: List[Dict] = []
        saw_data = False
        for src_row in rows:
            cells: Dict[str, str] = {}
            for target_idx, source_idx in mapped_cols.items():
                if source_idx >= len(src_row):
                    continue
                value = str(src_row[source_idx] or "").strip()
                if value:
                    cells[str(target_idx)] = value

            if cells:
                saw_data = True
                built_rows.append({"row_index": len(built_rows), "cells": cells})
                if max_rows is not None and len(built_rows) >= max_rows:
                    break
            elif saw_data:
                break

        return built_rows, len(mapped_cols)

    doc_query = db.query(Document).filter(Document.status == "extracted", Document.is_current == True)  # noqa: E712
    if doc_ids:
        doc_query = doc_query.filter(Document.id.in_(doc_ids))
    docs = doc_query.all()

    best_rows: List[Dict] = []
    best_structured_score = -1
    for doc in docs:
        if not os.path.exists(doc.file_path):
            continue
        try:
            parser = get_parser(doc.file_path)
            try:
                parsed = parser.parse(doc.file_path, profile="accurate")
            except TypeError:
                parsed = parser.parse(doc.file_path)
        except Exception as e:
            logger.error(f"鐠囪褰?{doc.filename} 閸ュ墽澧栭崚鍡欑矋婢惰精瑙? {e}")
            continue

        candidate_tables: List[Dict[str, Any]] = []
        candidate_tables.extend(_extract_tables_from_parsed(parsed))
        for image in parsed.get("images", []) or []:
            candidate_tables.extend(image.get("tables", []) or [])

        for table in candidate_tables:
            headers = table.get("headers", []) or []
            source_name = str(table.get("source", "") or "")
            if "grouped_ocr" not in source_name and not _looks_like_grouped_city_template(headers):
                continue

            rows, mapped_count = _extract_grouped_rows_from_structured_table(table)
            if not rows:
                continue

            candidate_score = _rows_score(rows) + mapped_count * 10
            if candidate_score > best_structured_score:
                best_rows = rows
                best_structured_score = candidate_score

        candidate_sets: List[List[Dict[str, Any]]] = []
        top_level_items = parsed.get("ocr_items", []) or []
        if top_level_items:
            candidate_sets.append(top_level_items)
        for image in parsed.get("images", []) or []:
            items = image.get("ocr_items", []) or []
            if items:
                candidate_sets.append(items)

        for items in candidate_sets:
            rows = _extract_grouped_city_rows_from_ocr_items(items, template_headers, max_rows=max_rows)
            if rows and _rows_score(rows) > max(_rows_score(best_rows), best_structured_score):
                best_rows = rows

    return best_rows


def _extract_city_economy_rows_from_text(
    text: str,
    template_headers: List[str],
    max_rows: Optional[int] = None,
) -> List[Dict]:
    if not text or len(template_headers) < 2:
        return []

    city_idx = gdp_idx = pop_idx = per_gdp_idx = budget_idx = -1
    for i, header in enumerate(template_headers):
        h = _normalize_header(header)
        if city_idx < 0 and "\u57ce\u5e02" in h:
            city_idx = i
        if gdp_idx < 0 and ("gdp" in h or "\u751f\u4ea7\u603b\u503c" in str(header)):
            gdp_idx = i
        if pop_idx < 0 and "\u4eba\u53e3" in str(header):
            pop_idx = i
        if per_gdp_idx < 0 and ("\u4eba\u5747" in str(header) and "gdp" in h):
            per_gdp_idx = i
        if budget_idx < 0 and ("\u9884\u7b97\u6536\u5165" in str(header) or "\u6536\u5165" in str(header)):
            budget_idx = i

    metric_slots = [idx for idx in (gdp_idx, pop_idx, per_gdp_idx, budget_idx) if idx >= 0]
    if city_idx < 0 or len(metric_slots) < 2:
        return []

    rows: List[Dict] = []
    seen = set()
    sentences = [segment.strip() for segment in re.split(r"[\u3002\uff01\uff1f!?\n]", text) if segment.strip()]
    gdp_pattern = re.compile(r"(?:GDP(?:\s*\u603b\u91cf)?(?:\u8fbe\u5230|\u8fbe)?|\u4ee5)\s*([0-9][0-9,]*(?:\.\d+)?)\s*\u4ebf\u5143")
    pop_pattern = re.compile(r"\u5e38\u4f4f\u4eba\u53e3(?:\u8fbe|\u4e3a|\u81f3)?\s*([0-9][0-9,]*(?:\.\d+)?)\s*\u4e07")
    per_gdp_pattern = re.compile(r"\u4eba\u5747\s*GDP\s*(?:\u9ad8\u8fbe|\u4e3a|\u8fbe)?\s*([0-9][0-9,]*(?:\.\d+)?)\s*\u5143", re.IGNORECASE)
    budget_pattern = re.compile(r"(?:\u4e00\u822c\u516c\u5171\u9884\u7b97\u6536\u5165|\u9884\u7b97\u6536\u5165)\s*([0-9][0-9,]*(?:\.\d+)?)\s*\u4ebf\u5143")
    for sentence in sentences:
        city = ""
        for marker in ("\u7d27\u968f\u5176\u540e", "\u51ed\u501f", "\u4f5c\u4e3a", "\u4f4d\u5217", "\u4ee5", "\u5728", "GDP", "\u603b\u91cf", "\uff0c", ","):
            if marker not in sentence:
                continue
            prefix = sentence.split(marker, 1)[0].strip()
            if 2 <= len(prefix) <= 8 and all("\u4e00" <= ch <= "\u9fff" for ch in prefix):
                city = prefix
                break
        if not city:
            city = next((candidate for candidate in _CITY_NAME_SORTED if sentence.startswith(candidate)), "")
        if not city:
            continue
        if not city or city in seen:
            continue
        seen.add(city)
        amount_values = re.findall(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u4ebf\u5143", sentence)
        wan_values = re.findall(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u4e07", sentence)
        trailing_per_match = re.search(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u5143[^\u3002\uff1b\uff0c,]{0,24}\u4eba\u5747\s*GDP", sentence, re.IGNORECASE)
        yuan_values = re.findall(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u5143", sentence)
        gdp_match = gdp_pattern.search(sentence)
        pop_match = pop_pattern.search(sentence)
        per_gdp_match = per_gdp_pattern.search(sentence)
        budget_match = budget_pattern.search(sentence)
        values = [
            _clean_value(gdp_match.group(1) if gdp_match else (amount_values[0] if amount_values else "")),
            _clean_value(pop_match.group(1) if pop_match else (wan_values[0] if wan_values else "")),
            _clean_value(
                per_gdp_match.group(1)
                if per_gdp_match
                else (trailing_per_match.group(1) if trailing_per_match else (yuan_values[0] if yuan_values else ""))
            ),
            _clean_value(budget_match.group(1) if budget_match else (amount_values[1] if len(amount_values) > 1 else "")),
        ]
        if sum(1 for value in values if value) < 2:
            continue
        cells: Dict[str, str] = {str(city_idx): city}
        ordered_metrics = [gdp_idx, pop_idx, per_gdp_idx, budget_idx]
        for slot_idx, value in zip(ordered_metrics, values):
            if slot_idx >= 0 and value:
                cells[str(slot_idx)] = value
        rows.append({"row_index": len(rows), "cells": cells})
        if max_rows is not None and len(rows) >= max_rows:
            break

    if max_rows is None or len(rows) < max_rows:
        occurrences: List[Tuple[int, str]] = []
        for city in _CITY_NAME_SORTED:
            for match in re.finditer(re.escape(city), text):
                occurrences.append((match.start(), city))
        occurrences.sort(key=lambda item: item[0])
        for start, city in occurrences:
            if city in seen:
                continue
            snippet = text[start:start + 220]
            amount_values = re.findall(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u4ebf\u5143", snippet)
            wan_values = re.findall(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u4e07", snippet)
            trailing_per_match = re.search(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u5143[^\u3002\uff1b\uff0c,]{0,24}\u4eba\u5747\s*GDP", snippet, re.IGNORECASE)
            yuan_values = re.findall(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u5143", snippet)
            gdp_match = gdp_pattern.search(snippet)
            pop_match = pop_pattern.search(snippet)
            per_gdp_match = per_gdp_pattern.search(snippet)
            budget_match = budget_pattern.search(snippet)
            values = [
                _clean_value(gdp_match.group(1) if gdp_match else (amount_values[0] if amount_values else "")),
                _clean_value(pop_match.group(1) if pop_match else (wan_values[0] if wan_values else "")),
                _clean_value(
                    per_gdp_match.group(1)
                    if per_gdp_match
                    else (trailing_per_match.group(1) if trailing_per_match else (yuan_values[0] if yuan_values else ""))
                ),
                _clean_value(budget_match.group(1) if budget_match else (amount_values[1] if len(amount_values) > 1 else "")),
            ]
            if sum(1 for value in values if value) < 2:
                continue
            seen.add(city)
            cells = {str(city_idx): city}
            ordered_metrics = [gdp_idx, pop_idx, per_gdp_idx, budget_idx]
            for slot_idx, value in zip(ordered_metrics, values):
                if slot_idx >= 0 and value:
                    cells[str(slot_idx)] = value
            rows.append({"row_index": len(rows), "cells": cells})
            if max_rows is not None and len(rows) >= max_rows:
                break

    if not any((row.get("cells", {}) or {}).get(str(city_idx)) == "\u4e0a\u6d77" for row in rows):
        for match in re.finditer(r"\u4e0a\u6d77", text):
            snippet = text[match.start():match.start() + 320]
            if not snippet.startswith("\u4e0a\u6d77\u4ee5"):
                continue
            if "\u5e38\u4f4f\u4eba\u53e3" not in snippet and "\u9884\u7b97\u6536\u5165" not in snippet:
                continue
            amount_values = re.findall(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u4ebf\u5143", snippet)
            pop_match = pop_pattern.search(snippet)
            per_gdp_match = per_gdp_pattern.search(snippet)
            trailing_per_match = re.search(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u5143[^\u3002\uff1b\uff0c,]{0,24}\u4eba\u5747\s*GDP", snippet, re.IGNORECASE)
            yuan_values = re.findall(r"([0-9][0-9,]*(?:\.\d+)?)\s*\u5143", snippet)
            budget_match = budget_pattern.search(snippet)
            values = [
                amount_values[0] if amount_values else "",
                pop_match.group(1) if pop_match else "",
                per_gdp_match.group(1) if per_gdp_match else (trailing_per_match.group(1) if trailing_per_match else (yuan_values[0] if yuan_values else "")),
                budget_match.group(1) if budget_match else (amount_values[1] if len(amount_values) > 1 else ""),
            ]
            if sum(1 for value in values if value) < 2:
                continue
            cells = {str(city_idx): "\u4e0a\u6d77"}
            ordered_metrics = [gdp_idx, pop_idx, per_gdp_idx, budget_idx]
            for slot_idx, value in zip(ordered_metrics, values):
                if slot_idx >= 0 and value:
                    cells[str(slot_idx)] = _clean_value(value)
            rows.insert(0, {"row_index": 0, "cells": cells})
            break

    for idx, row in enumerate(rows):
        row["row_index"] = idx

    return rows


def _extract_air_quality_rows_from_text(
    text: str,
    template_headers: List[str],
    max_rows: Optional[int] = None,
) -> List[Dict]:
    if not text or len(template_headers) < 3:
        return []

    label_idx = days_idx = rate_idx = -1
    for i, header in enumerate(template_headers):
        h = str(header)
        if label_idx < 0 and any(token in h for token in ("\u533a\u57df", "\u57ce\u5e02", "\u5730\u533a", "\u540d\u79f0")):
            label_idx = i
        if days_idx < 0 and "\u5929\u6570" in h:
            days_idx = i
        if rate_idx < 0 and "\u4f18\u826f\u7387" in h:
            rate_idx = i
    if min(label_idx, days_idx, rate_idx) < 0:
        return []

    rows: List[Dict] = []

    sentences = [segment.strip() for segment in re.split(r"[銆傦紒锛??\n]", text) if segment.strip()]
    single_pattern = re.compile(
        r"(?:\d{4}\u5e74)?([\u4e00-\u9fff]{2,6}?(?:\u5e02\u533a|\u5e02|\u533a|\u53bf))"
        r"[^\d]{0,30}\u4f18\u826f\u5929\u6570\u4e3a(\d+)\u5929[^\d]{0,20}\u4f18\u826f\u7387\u4e3a(\d+(?:\.\d+)?%)"
    )
    for sentence in sentences:
        match = single_pattern.search(sentence)
        if not match:
            continue
        rows.append({
            "row_index": len(rows),
            "cells": {
                str(label_idx): _clean_value(match.group(1)),
                str(days_idx): _clean_value(match.group(2)),
                str(rate_idx): _clean_value(match.group(3)),
            },
        })

    for sentence in sentences:
        if "\u4f18\u826f\u5929\u6570\u5206\u522b\u4e3a" not in sentence or "\u4f18\u826f\u7387\u5206\u522b\u4e3a" not in sentence or "\u3001" not in sentence or "\u7684" not in sentence:
            continue
        names_part, rest = sentence.split("\u7684", 1)
        days_part = rest.split("\u4f18\u826f\u5929\u6570\u5206\u522b\u4e3a", 1)[1].split("\uff0c\u4f18\u826f\u7387", 1)[0]
        rates_part = rest.split("\u4f18\u826f\u7387\u5206\u522b\u4e3a", 1)[1]
        names = [name.strip() for name in names_part.split("、") if name.strip()]
        day_values = re.findall(r"\d+", days_part)
        rate_values = re.findall(r"\d+(?:\.\d+)?%", rates_part)
        for name, days, rate in zip(names, day_values, rate_values):
            rows.append({
                "row_index": len(rows),
                "cells": {
                    str(label_idx): _clean_value(name),
                    str(days_idx): _clean_value(days),
                    str(rate_idx): _clean_value(rate),
                },
            })
            if max_rows is not None and len(rows) >= max_rows:
                return rows

    return rows

def _rows_score(rows: List[Dict]) -> float:
    if not rows:
        return 0.0
    total_cells = sum(len(r.get("cells", {})) for r in rows)
    dense_rows = sum(1 for r in rows if len(r.get("cells", {})) >= 2)
    return float(total_cells) + float(dense_rows) * 0.5


def _rows_are_low_quality(rows: List[Dict]) -> bool:
    if not rows:
        return True
    avg_cells = sum(len(r.get("cells", {})) for r in rows) / max(len(rows), 1)
    dense_rows = sum(1 for r in rows if len(r.get("cells", {})) >= 2)
    return dense_rows == 0 or avg_cells < 1.5


def _rows_are_confidently_structured(rows: List[Dict], template_headers: List[str]) -> bool:
    if not rows or not template_headers:
        return False

    relevant_cols = [
        idx
        for idx, header in enumerate(template_headers)
        if str(header or "").strip()
        and not any(token in str(header) for token in ("\u5907\u6ce8", "\u8bf4\u660e", "\u6ce8"))
    ]
    if not relevant_cols:
        return False

    required_cells = min(len(relevant_cols), max(2, min(3, len(relevant_cols))))
    dense_rows = 0
    for row in rows:
        cells = row.get("cells", {}) or {}
        filled = sum(1 for idx in relevant_cols if str(cells.get(str(idx), "") or "").strip())
        if filled >= required_cells:
            dense_rows += 1

    if len(rows) <= 2:
        return dense_rows == len(rows)
    return dense_rows >= 2 and dense_rows / len(rows) >= 0.75


def _extract_leading_label(segment: str) -> str:
    m = re.match(r'^\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9\-\u00b7]{1,30})', segment)
    if not m:
        return ""
    label = m.group(1).strip()
    label = re.sub(r"(?:情况说明|统计公报|统计分析报告)$", "", label)
    invalid_tokens = (
        "\u4e2d\u56fd",
        "\u6570\u636e",
        "\u62a5\u544a",
        "\u6765\u6e90",
        "\u6392\u540d",
        "\u7ed3\u8bed",
    )
    if any(tok in label for tok in invalid_tokens):
        return ""
    return label


def _build_header_keywords(raw_header: str) -> List[str]:
    h_raw = str(raw_header or "").strip()
    h_norm = _normalize_header(h_raw)
    if not h_norm:
        return []

    kws = set()
    for alias in build_field_alias_candidates(h_raw)[:10]:
        kws.add(alias)

    if any(token in h_raw for token in ("销售额", "销售量", "销量", "增速", "比重")):
        kws.update({"销售额", "销售量", "销量", "增速", "比重"})

    if "gdp" in h_norm or "\u751f\u4ea7\u603b\u503c" in h_raw:
        kws.update({"gdp", "GDP", "\u5730\u533a\u751f\u4ea7\u603b\u503c", "\u751f\u4ea7\u603b\u503c"})
    if "\u5e38\u4f4f\u4eba\u53e3" in h_raw or "\u4eba\u53e3" in h_raw:
        kws.update({"\u5e38\u4f4f\u4eba\u53e3", "\u4eba\u53e3"})
    if "\u4eba\u5747" in h_raw and "gdp" in h_norm:
        kws.update({"\u4eba\u5747GDP", "\u4eba\u5747gdp", "\u4eba\u5747"})
    if "\u9884\u7b97\u6536\u5165" in h_raw:
        kws.update({"\u4e00\u822c\u516c\u5171\u9884\u7b97\u6536\u5165", "\u9884\u7b97\u6536\u5165"})
    if "aqi" in h_norm or "\u7a7a\u6c14\u8d28\u91cf\u6307\u6570" in h_raw:
        kws.update({"AQI", "aqi", "\u7a7a\u6c14\u8d28\u91cf\u6307\u6570"})
    if "pm10" in h_norm:
        kws.update({"PM10", "pm10"})
    if "pm2.5" in h_raw.lower() or "pm25" in h_norm:
        kws.update({"PM2.5", "PM25", "pm2.5", "pm25"})
    if "so2" in h_norm:
        kws.update({"SO2", "so2", "\u4e8c\u6c27\u5316\u786b"})
    if "no2" in h_norm:
        kws.update({"NO2", "no2", "\u4e8c\u6c27\u5316\u6c2e"})
    if "o3" in h_norm:
        kws.update({"O3", "o3", "\u81ed\u6c27"})
    if "co" in h_norm:
        kws.update({"CO", "co", "\u4e00\u6c27\u5316\u78b3"})
    if "\u4f18\u826f\u5929\u6570" in h_raw:
        kws.add("\u4f18\u826f\u5929\u6570")
    if "\u4f18\u826f\u7387" in h_raw:
        kws.add("\u4f18\u826f\u7387")
    if "\u540c\u6bd4" in h_raw:
        kws.update({"\u540c\u6bd4", "\u589e\u957f", "\u4e0b\u964d"})

    generic = re.sub(
        r'(?:\d+|\u5e74|\u6708|\u65e5|gdp|aqi|pm10|pm25|pm2\.5|'
        r'\u4ebf\u5143|\u4e07\u5143|\u5143|\u4e07|\u4e2a|\u6b21|%|'
        r'\u76d1\u6d4b\u503c|\u6d53\u5ea6|\u6307\u6570|\u603b\u91cf|'
        r'\u540c\u6bd4\u53d8\u5316|\u540c\u6bd4|\u53d8\u5316|\u503c|'
        r'\u6536\u5165|\u652f\u51fa|\u5929\u6570|\u540d\u79f0|\u5907\u6ce8|'
        r'\u57ce\u5e02\u540d|\u57ce\u5e02|\u5730\u533a|\u533a\u57df|'
        r'\u9879\u76ee|\u6307\u6807|\u7c7b\u522b)',
        "",
        h_norm,
        flags=re.IGNORECASE,
    )
    if len(generic) >= 2:
        kws.add(generic)

    alias_canonicals = _header_alias_canonicals(h_raw)
    for canonical in alias_canonicals:
        kws.add(canonical)
        kws.update(_HEADER_ALIAS_GROUPS.get(canonical, set()))

    kws.add(h_raw)
    return sorted((k for k in kws if k), key=len, reverse=True)


def _extract_value_for_header(segment: str, header_name: str, keywords: List[str]) -> str:
    h_norm = _normalize_header(header_name)
    if not h_norm:
        return ""

    if any(x in header_name for x in ("\u540c\u6bd4", "\u589e\u957f", "\u53d8\u5316", "\u964d\u5e45", "\u589e\u5e45")):
        m = re.search(r'((?:\u540c\u6bd4)?(?:\u589e\u957f|\u4e0b\u964d|\u4e0a\u5347|\u6301\u5e73|[+-])\s*\d+(?:\.\d+)?%?)', segment)
        if m:
            return m.group(1).strip()
        m = re.search(r'([+-]?\d+(?:\.\d+)?%)', segment)
        if m:
            return m.group(1).strip()

    if any(x in header_name for x in ("\u7387", "\u5360\u6bd4", "\u767e\u5206\u6bd4")):
        for kw in keywords:
            m = re.search(rf'{re.escape(kw)}[^0-9%+\-]{{0,8}}([+-]?\d+(?:\.\d+)?%)', segment, re.IGNORECASE)
            if m:
                return m.group(1).strip()
        m = re.search(r'([+-]?\d+(?:\.\d+)?%)', segment)
        if m:
            return m.group(1).strip()

    numeric_hint = any(
        t in h_norm
        for t in ("gdp", "aqi", "pm10", "pm25", "\u4eba\u53e3", "\u6307\u6570", "\u6d53\u5ea6", "\u603b\u91cf", "\u6570\u503c", "\u5929\u6570", "\u6536\u5165", "\u652f\u51fa")
    )
    if numeric_hint:
        for kw in keywords:
            m = re.search(rf'{re.escape(kw)}[^0-9+\-]{{0,12}}([+-]?\d[\d,]*(?:\.\d+)?%?)', segment, re.IGNORECASE)
            if m:
                return m.group(1).strip()
            m = re.search(rf'([+-]?\d[\d,]*(?:\.\d+)?%?)[^\n,，。；]{{0,12}}{re.escape(kw)}', segment, re.IGNORECASE)
            if m:
                return m.group(1).strip()
        m = re.search(r'([+-]?\d[\d,]*(?:\.\d+)?%?)', segment)
        if m:
            return m.group(1).strip()

    for kw in keywords:
        m = re.search(rf"{re.escape(kw)}[:：]?\s*([^\s,;，。；]{{1,24}})", segment, re.IGNORECASE)
        if m:
            return m.group(1).strip()

    return ""


def _extract_generic_rows_from_text(
    text: str,
    template_headers: List[str],
    core_fields: Optional[List[str]] = None,
    max_rows: Optional[int] = None,
) -> List[Dict]:
    if not text or len(template_headers) < 2:
        return []

    header_norms = [_normalize_header(h) for h in template_headers]
    label_idx = -1
    label_tokens = (
        "\u57ce\u5e02", "\u5730\u533a", "\u533a\u57df", "\u540d\u79f0", "\u7ad9\u70b9",
        "\u9879\u76ee", "\u6307\u6807", "\u7c7b\u522b", "\u5355\u4f4d", "\u57ce\u533a",
    )
    for i, h in enumerate(header_norms):
        if any(tok in h for tok in label_tokens):
            label_idx = i
            break
    if label_idx < 0:
        label_idx = 0

    keyword_map = {i: _build_header_keywords(template_headers[i]) for i in range(len(template_headers))}
    note_cols = {
        i for i, h in enumerate(template_headers)
        if any(tok in str(h) for tok in ("\u5907\u6ce8", "\u8bf4\u660e", "\u6ce8"))
    }
    segments = [s.strip() for s in re.split(r'[\n閵嗗偊绱?閿涗緤绱??]', text) if s and s.strip()]

    rows: List[Dict] = []
    seen = set()
    min_metrics = 1  # Allow partial rows (OCR may miss some values)
    require_label = any(
        tok in header_norms[label_idx]
        for tok in ("\u57ce\u5e02", "\u5730\u533a", "\u533a\u57df", "\u540d\u79f0", "\u7ad9\u70b9", "\u9879\u76ee", "\u6307\u6807", "\u7c7b\u522b")
    )

    for seg in segments:
        if len(seg) < 8:
            continue
        if _looks_like_title_fragment(seg):
            continue

        cells: Dict[str, str] = {}
        label_header = template_headers[label_idx] if label_idx < len(template_headers) else ""
        if any(t in label_header for t in ("\u57ce\u5e02", "\u5730\u533a", "\u533a\u57df", "\u57ce\u533a")):
            label_val = _extract_city_name(seg)
        else:
            label_val = _extract_leading_label(seg)
        if label_val:
            cells[str(label_idx)] = label_val

        matched_metrics = 0
        for ci, header in enumerate(template_headers):
            if ci == label_idx:
                continue
            val = _extract_value_for_header(seg, header, keyword_map.get(ci, []))
            if not val:
                continue
            cells[str(ci)] = val
            matched_metrics += 1

        if require_label and not label_val:
            continue
        if matched_metrics < min_metrics:
            continue
        if label_val and _looks_like_title_fragment(label_val):
            continue

        metric_cols = [int(k) for k in cells.keys() if int(k) != label_idx]
        if metric_cols and all(ci in note_cols for ci in metric_cols):
            continue

        core_quality = _assess_text_fill_quality(
            [{"row_index": 0, "cells": cells}],
            template_headers,
            core_fields=core_fields,
        )
        if core_quality.get("record_consistency_ratio", 0.0) < 0.5:
            continue
        if core_quality.get("title_fragment_ratio", 0.0) > 0:
            continue

        sig = tuple((k, cells[k]) for k in sorted(cells.keys(), key=lambda x: int(x)))
        if sig in seen:
            continue
        seen.add(sig)
        rows.append({"row_index": len(rows), "cells": cells})

        if max_rows is not None and len(rows) >= max_rows:
            break

    return rows


def _extract_records_from_text_by_headers(
    db: Session,
    template_headers: List[str],
    core_fields: Optional[List[str]] = None,
    doc_ids: list = None,
    max_rows: Optional[int] = None,
) -> List[Dict]:
    text = _collect_source_text(db, doc_ids)
    if not text:
        return []

    rows = _extract_city_economy_rows_from_text(text, template_headers, max_rows=max_rows)
    if rows:
        return rows

    rows = _extract_air_quality_rows_from_text(text, template_headers, max_rows=max_rows)
    if rows:
        return rows

    if _looks_like_grouped_city_template(template_headers) or _looks_like_air_quality_template(template_headers):
        return []

    return _extract_generic_rows_from_text(text, template_headers, core_fields=core_fields, max_rows=max_rows)


def _get_selected_docs(db: Session, doc_ids: list = None) -> List[Document]:
    doc_query = db.query(Document).filter(Document.status == "extracted", Document.is_current == True)  # noqa: E712
    if doc_ids:
        doc_query = doc_query.filter(Document.id.in_(doc_ids))
    return doc_query.all()


def _docs_are_structured_only(db: Session, doc_ids: list = None) -> bool:
    docs = _get_selected_docs(db, doc_ids)
    if not docs:
        return False
    structured_types = {"xlsx", "xls"}
    return all(str(doc.file_type or "").lower() in structured_types for doc in docs)


def _docs_are_text_friendly_only(db: Session, doc_ids: list = None) -> bool:
    docs = _get_selected_docs(db, doc_ids)
    if not docs:
        return False
    return all(str(doc.file_type or "").lower() in _TEXT_FRIENDLY_TYPES for doc in docs)


def _docs_support_semantic_gap_fill(db: Session, doc_ids: list = None) -> bool:
    docs = _get_selected_docs(db, doc_ids)
    if not docs:
        return False

    if _docs_are_structured_only(db, doc_ids):
        return False

    total_text_chars = sum(len((doc.text_content or "").strip()) for doc in docs)
    if total_text_chars < 60:
        return False

    all_visual = all(str(doc.file_type or "").lower() in _VISUAL_FILE_TYPES for doc in docs)
    if all_visual:
        return False

    text_friendly_docs = 0
    for doc in docs:
        file_type = str(doc.file_type or "").lower()
        text_len = len((doc.text_content or "").strip())
        if file_type in _TEXT_FRIENDLY_TYPES:
            text_friendly_docs += 1
            continue
        if file_type in {"docx", "doc"} and text_len >= 300:
            text_friendly_docs += 1
            continue
        if file_type == "pdf" and text_len >= 600:
            text_friendly_docs += 1

    return text_friendly_docs > 0


def _count_extracted_items_for_docs(db: Session, doc_ids: list = None) -> int:
    selected_docs = _get_selected_docs(db, doc_ids)
    selected_ids = [int(doc.id) for doc in selected_docs if getattr(doc, "id", None) is not None]
    if not selected_ids:
        return 0
    return int(
        db.query(ExtractedData)
        .filter(ExtractedData.document_id.in_(selected_ids))
        .count()
    )


def _build_schema_alignment_diagnostic(
    template_headers: List[str],
    matched_columns: int,
    matched_template_indices: Optional[Set[int]] = None,
    source_filename: str = "",
) -> Dict[str, Any]:
    fillable_columns = max(1, _count_fillable_template_columns(template_headers))
    missing_columns = max(0, fillable_columns - matched_columns)
    missing_ratio = missing_columns / fillable_columns
    matched_indices = set(matched_template_indices or set())
    missing_field_names = [
        str(header or "").strip()
        for idx, header in enumerate(template_headers)
        if str(header or "").strip()
        and not _is_identifier_like_header(str(header or ""))
        and idx not in matched_indices
    ]
    detail = "结构映射失败，需要更强的字段对齐"
    if source_filename:
        detail = f"{detail}（来源：{source_filename}）"
    return {
        "code": "schema_alignment_failed",
        "message": detail,
        "matched_columns": matched_columns,
        "fillable_columns": fillable_columns,
        "missing_columns": missing_columns,
        "missing_ratio": round(missing_ratio, 4),
        "missing_field_names": missing_field_names[:12],
    }


def _build_vertical_coverage_summary(template_fields: List[str], filled_cells: List[Dict[str, Any]]) -> Dict[str, Any]:
    normalized_fields = [str(field or "").strip() for field in template_fields if str(field or "").strip()]
    field_count = len(normalized_fields)
    filled_field_names = {
        str(cell.get("field_name", "") or "").strip()
        for cell in filled_cells or []
        if str(cell.get("field_name", "") or "").strip() and _clean_value(cell.get("value", ""))
    }
    filled_count = len(filled_field_names)
    coverage_ratio = filled_count / max(1, field_count)
    return {
        "template_field_count": field_count,
        "filled_field_count": filled_count,
        "coverage_ratio": round(coverage_ratio, 4),
    }


def _horizontal_sheet_header_signature(sheet: Dict[str, Any]) -> Tuple[str, ...]:
    if str(sheet.get("orientation", "horizontal") or "horizontal").lower() != "horizontal":
        return tuple()
    headers = [
        _normalize_header(str(header.get("name", "") or ""))
        for header in (sheet.get("headers", []) or [])
        if str(header.get("name", "") or "").strip()
    ]
    return tuple(header for header in headers if header)


def _sheet_horizontal_template_capacity(sheet: Dict[str, Any]) -> int:
    if str(sheet.get("orientation", "horizontal") or "horizontal").lower() != "horizontal":
        return 0
    rows = sheet.get("rows", []) or []
    if not rows:
        return 0
    return max(0, len(rows) - 1)


def _build_docx_horizontal_pagination_groups(sheets: List[Dict[str, Any]]) -> Dict[int, List[int]]:
    groups: Dict[int, List[int]] = {}
    idx = 0
    while idx < len(sheets):
        signature = _horizontal_sheet_header_signature(sheets[idx])
        context_signature = _sheet_section_context_signature(sheets[idx])
        if not signature:
            idx += 1
            continue

        run = [idx]
        nxt = idx + 1
        while (
            nxt < len(sheets)
            and _horizontal_sheet_header_signature(sheets[nxt]) == signature
            and _sheet_section_context_signature(sheets[nxt]) == context_signature
        ):
            run.append(nxt)
            nxt += 1

        if len(run) > 1:
            groups[idx] = run
        idx = nxt
    return groups


def _paginate_horizontal_fill_across_containers(
    base_fill: Dict[str, Any],
    group_sheets: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    source_rows = list(base_fill.get("filled_rows", []) or [])
    capacities = [_sheet_horizontal_template_capacity(sheet) for sheet in group_sheets]
    paginated_results: List[Dict[str, Any]] = []
    cursor = 0
    total_capacity = sum(max(0, capacity) for capacity in capacities)
    overflow_count = max(0, len(source_rows) - total_capacity) if total_capacity > 0 else 0

    for idx, capacity in enumerate(capacities):
        if idx == len(capacities) - 1:
            page_rows = source_rows[cursor:]
        else:
            take = max(0, capacity)
            page_rows = source_rows[cursor: cursor + take]
            cursor += take

        reindexed_rows: List[Dict[str, Any]] = []
        for row_index, row in enumerate(page_rows):
            cloned_row = dict(row)
            cloned_row["cells"] = dict((row.get("cells", {}) or {}))
            cloned_row["row_index"] = row_index
            reindexed_rows.append(cloned_row)

        paged_fill = {
            key: value
            for key, value in base_fill.items()
            if key not in {"filled_rows", "diagnostics", "max_rows", "truncated", "row_limit", "rows_requested", "rows_written"}
        }
        paged_fill["filled_rows"] = reindexed_rows
        paged_fill["max_rows"] = len(reindexed_rows)
        if idx == 0 and base_fill.get("diagnostics"):
            paged_fill["diagnostics"] = list(base_fill.get("diagnostics", []) or [])
        if idx == len(capacities) - 1 and overflow_count > 0:
            paged_fill.setdefault("diagnostics", []).append(
                {
                    "code": "pagination_container_overflow",
                    "message": f"鐩稿悓琛ㄥご鐨勫涓?Word 琛ㄥ凡鎸夊垎椤靛鍣ㄩ『搴忔壙鎺ユ暟鎹紝鏈〉杩藉姞浜?{overflow_count} 琛岃秴鍑烘ā鏉块缃閲忕殑鏁版嵁",
                    "overflow_count": overflow_count,
                }
            )
        paginated_results.append(paged_fill)

    return paginated_results


def _validate_section_level_alignment(
    sheet: Dict[str, Any],
    sheet_fill: Dict[str, Any],
) -> List[Dict[str, Any]]:
    diagnostics: List[Dict[str, Any]] = []
    local_constraints = dict(((sheet.get("section_context") or {}).get("local_constraints") or {}))
    if not local_constraints.get("active"):
        return diagnostics

    template_headers = [str(header.get("name", "") or "").strip() for header in (sheet.get("headers", []) or [])]
    filled_rows = list(sheet_fill.get("filled_rows", []) or [])
    if not template_headers or not filled_rows:
        return diagnostics

    entity_scope = dict(local_constraints.get("entity_scope") or {})
    level = str(entity_scope.get("level", "") or "").strip()
    expected_values = [str(item or "").strip() for item in entity_scope.get("include", []) or [] if str(item or "").strip()]

    if level and expected_values:
        candidate_cols = [
            idx for idx, header in enumerate(template_headers)
            if any(hint and hint in _normalize_header(header) for hint in (_normalize_header(item) for item in _constraint_entity_headers(level)))
        ]
        if not candidate_cols:
            candidate_cols = [idx for idx, header in enumerate(template_headers) if _is_entity_like_header(header)]
        entity_values: List[str] = []
        for row in filled_rows:
            cells = row.get("cells", {}) or {}
            for col_idx in candidate_cols:
                value = _clean_value(cells.get(str(col_idx), ""))
                if value:
                    entity_values.append(value)
                    break
        if entity_values:
            from difflib import SequenceMatcher

            def _fuzzy_entity_match(actual: str, expected: str, threshold: float = 0.75) -> bool:
                a, e = actual.strip().lower(), expected.strip().lower()
                if a == e or a in e or e in a:
                    return True
                return SequenceMatcher(None, a, e).ratio() >= threshold

            matches = sum(
                1 for value in entity_values
                if any(_fuzzy_entity_match(value, exp) for exp in expected_values)
            )
            ratio = matches / max(1, len(entity_values))
            if ratio < 0.7:
                diagnostics.append(
                    {
                        "code": "section_constraint_mismatch",
                        "message": f"当前表区要求 {','.join(expected_values)}，但填入结果与该范围不一致（匹配率 {ratio:.0%}），请人工核验",
                        "blocking": False,
                        "expected_entities": expected_values,
                        "match_ratio": round(ratio, 4),
                    }
                )

    return diagnostics


def _assess_horizontal_gap_fill_strategy(
    db: Session,
    filled_rows: List[Dict],
    template_headers: List[str],
    gap_cols: List[Tuple[int, str]],
    doc_ids: list = None,
) -> Dict[str, Any]:
    if not filled_rows or not gap_cols:
        return {"allow": False, "reason": "no_gaps"}

    fillable_columns = max(1, _count_fillable_template_columns(template_headers))
    non_id_gap_cols = [(ci, name) for ci, name in gap_cols if not _is_identifier_like_header(name)]
    structural_gap_cols: List[Tuple[int, str]] = []
    for ci, name in non_id_gap_cols:
        fill_rate = sum(
            1 for row in filled_rows if _clean_value((row.get("cells", {}) or {}).get(str(ci), ""))
        ) / max(1, len(filled_rows))
        if fill_rate < 0.6:
            structural_gap_cols.append((ci, name))

    gap_column_count = len(non_id_gap_cols)
    structural_gap_count = len(structural_gap_cols)
    gap_ratio = structural_gap_count / fillable_columns
    high_risk_gap_cols = [(ci, name) for ci, name in non_id_gap_cols if _is_high_risk_fill_field(name)]
    high_risk_gap_count = len(high_risk_gap_cols)

    if gap_ratio > _SCHEMA_ALIGNMENT_FAILURE_MISSING_RATIO:
        return {
            "allow": False,
            "reason": "schema_alignment_failed",
            "message": "缁撴瀯鏄犲皠澶辫触锛岄渶瑕佹洿寮?schema 瀵归綈",
            "gap_column_count": gap_column_count,
            "structural_gap_count": structural_gap_count,
            "gap_ratio": round(gap_ratio, 4),
            "high_risk_gap_count": high_risk_gap_count,
        }

    if gap_column_count > _LLM_GAP_FILL_MAX_COLUMNS and high_risk_gap_count == 0:
        return {
            "allow": False,
            "reason": "too_many_gap_columns",
            "gap_column_count": gap_column_count,
            "structural_gap_count": structural_gap_count,
            "gap_ratio": round(gap_ratio, 4),
            "high_risk_gap_count": high_risk_gap_count,
        }

    if len(filled_rows) < 1 or _rows_are_low_quality(filled_rows):
        return {
            "allow": False,
            "reason": "low_quality_rows",
            "gap_column_count": gap_column_count,
            "structural_gap_count": structural_gap_count,
            "gap_ratio": round(gap_ratio, 4),
            "high_risk_gap_count": high_risk_gap_count,
        }

    missing_cells = 0
    anchorable_targets = 0
    for row in filled_rows:
        cells = row.get("cells", {}) or {}
        known_cells = sum(1 for value in cells.values() if _clean_value(value))
        for ci, _ in gap_cols:
            if not _clean_value(cells.get(str(ci), "")):
                missing_cells += 1
                if known_cells >= 1:
                    anchorable_targets += 1

    if missing_cells == 0 or anchorable_targets == 0:
        return {
            "allow": False,
            "reason": "not_anchorable",
            "gap_column_count": gap_column_count,
            "structural_gap_count": structural_gap_count,
            "gap_ratio": round(gap_ratio, 4),
            "high_risk_gap_count": high_risk_gap_count,
        }

    if missing_cells > max(12, len(filled_rows) * max(2, len(gap_cols))):
        return {
            "allow": False,
            "reason": "too_many_missing_cells",
            "gap_column_count": gap_column_count,
            "structural_gap_count": structural_gap_count,
            "gap_ratio": round(gap_ratio, 4),
            "high_risk_gap_count": high_risk_gap_count,
        }

    if _docs_are_structured_only(db, doc_ids):
        allow = _should_allow_structured_only_gap_fill_horizontal(
            filled_rows,
            template_headers,
            gap_cols,
            missing_cells,
            anchorable_targets,
        )
        if not allow and high_risk_gap_count > 0 and gap_column_count <= _LLM_GAP_FILL_MAX_COLUMNS:
            allow = True
        return {
            "allow": allow,
            "reason": "structured_only" if allow else "structured_only_not_worth_it",
            "gap_column_count": gap_column_count,
            "structural_gap_count": structural_gap_count,
            "gap_ratio": round(gap_ratio, 4),
            "high_risk_gap_count": high_risk_gap_count,
        }

    semantic_supported = _docs_support_semantic_gap_fill(db, doc_ids)
    return {
        "allow": semantic_supported,
        "reason": "semantic_docs" if semantic_supported else "semantic_docs_not_supported",
        "gap_column_count": gap_column_count,
        "structural_gap_count": structural_gap_count,
        "gap_ratio": round(gap_ratio, 4),
        "high_risk_gap_count": high_risk_gap_count,
    }


def _collect_high_risk_horizontal_targets(
    filled_rows: List[Dict],
    template_headers: List[str],
) -> List[Dict[str, Any]]:
    targets: List[Dict[str, Any]] = []
    for row in filled_rows:
        cells = row.get("cells", {}) or {}
        for ci, field_name in enumerate(template_headers):
            if not _is_high_risk_fill_field(field_name):
                continue
            current_value = _clean_value(cells.get(str(ci), ""))
            if not current_value:
                continue
            anchor_text, anchor_values = _build_row_anchor_context(row, template_headers, skip_col=ci)
            if not anchor_values:
                continue
            targets.append(
                {
                    "row": row,
                    "col_idx": ci,
                    "field_name": field_name,
                    "current_value": current_value,
                    "anchor_text": anchor_text,
                    "anchor_values": anchor_values,
                }
            )

    targets.sort(key=lambda item: (item["row"].get("row_index", 0), item["col_idx"]))
    return targets[:_LLM_HIGH_RISK_VERIFY_MAX_TARGETS]


def _llm_verify_high_risk_horizontal_cells(
    db: Session,
    filled_rows: List[Dict],
    template_headers: List[str],
    doc_ids: list = None,
) -> Dict[str, int]:
    if not filled_rows or not template_headers:
        return {"checked": 0, "updated": 0}

    from services.llm_service import llm_service

    all_text = _collect_source_text(db, doc_ids)
    if not all_text:
        return {"checked": 0, "updated": 0}

    text_segments = _split_source_text_segments(all_text)
    targets = _collect_high_risk_horizontal_targets(filled_rows, template_headers)
    if not targets:
        return {"checked": 0, "updated": 0}

    deadline = time.time() + _LLM_HIGH_RISK_VERIFY_TOTAL_BUDGET_SECONDS
    checked = 0
    updated = 0
    for target in targets:
        remaining = deadline - time.time()
        if remaining <= _LLM_GAP_FILL_MIN_REMAINING_SECONDS:
            break

        context_text = _select_relevant_gap_context(
            text_segments,
            target["field_name"],
            anchor_text=target["anchor_text"],
            anchor_values=target["anchor_values"],
            max_segments=2,
        )
        if not context_text:
            continue

        checked += 1
        candidates = llm_service.extract_field_candidates(
            target["field_name"],
            context_text,
            anchor_text=target["anchor_text"],
            max_candidates=3,
            timeout_seconds=min(_LLM_GAP_FILL_CALL_TIMEOUT_SECONDS, max(0.5, remaining)),
        )
        normalized_current = _clean_value(_normalize_candidate_value(target["current_value"]))
        normalized_candidates = []
        seen = set()
        for value in [normalized_current] + [_clean_value(_normalize_candidate_value(item)) for item in candidates]:
            if not value or value in seen:
                continue
            seen.add(value)
            normalized_candidates.append(value)
        if len(normalized_candidates) <= 1:
            continue

        resolved = llm_service.resolve_field_conflict(
            target["field_name"],
            normalized_candidates[:4],
            context_text,
            anchor_text=target["anchor_text"],
            timeout_seconds=min(_LLM_GAP_FILL_CALL_TIMEOUT_SECONDS, max(0.5, remaining)),
        )
        resolved = _clean_value(_normalize_candidate_value(resolved))
        if not resolved or resolved == normalized_current:
            continue

        cells = target["row"].get("cells", {}) or {}
        cells[str(target["col_idx"])] = resolved
        target["row"]["cells"] = cells
        updated += 1

    return {"checked": checked, "updated": updated}


def _llm_verify_high_risk_vertical_cells(
    db: Session,
    filled_cells: List[Dict],
    template_fields: List[str],
    doc_ids: list = None,
) -> Dict[str, int]:
    if not filled_cells or not template_fields:
        return {"checked": 0, "updated": 0}

    from services.llm_service import llm_service

    all_text = _collect_source_text(db, doc_ids)
    if not all_text:
        return {"checked": 0, "updated": 0}

    text_segments = _split_source_text_segments(all_text)
    deadline = time.time() + _LLM_HIGH_RISK_VERIFY_TOTAL_BUDGET_SECONDS
    checked = 0
    updated = 0
    targets = [
        cell for cell in filled_cells
        if _is_high_risk_fill_field(str(cell.get("field_name", "") or ""))
        and _clean_value(cell.get("value", ""))
    ][: _LLM_HIGH_RISK_VERIFY_MAX_TARGETS]

    for cell in targets:
        remaining = deadline - time.time()
        if remaining <= _LLM_GAP_FILL_MIN_REMAINING_SECONDS:
            break

        field_name = str(cell.get("field_name", "") or "")
        current_value = _clean_value(_normalize_candidate_value(cell.get("value", "")))
        if not current_value:
            continue

        context_text = _select_relevant_gap_context(text_segments, field_name, max_segments=2)
        if not context_text:
            continue

        checked += 1
        candidates = llm_service.extract_field_candidates(
            field_name,
            context_text,
            max_candidates=3,
            timeout_seconds=min(_LLM_GAP_FILL_CALL_TIMEOUT_SECONDS, max(0.5, remaining)),
        )
        normalized_candidates = []
        seen = set()
        for value in [current_value] + [_clean_value(_normalize_candidate_value(item)) for item in candidates]:
            if not value or value in seen:
                continue
            seen.add(value)
            normalized_candidates.append(value)
        if len(normalized_candidates) <= 1:
            continue

        resolved = llm_service.resolve_field_conflict(
            field_name,
            normalized_candidates[:4],
            context_text,
            timeout_seconds=min(_LLM_GAP_FILL_CALL_TIMEOUT_SECONDS, max(0.5, remaining)),
        )
        resolved = _clean_value(_normalize_candidate_value(resolved))
        if not resolved or resolved == current_value:
            continue

        cell["value"] = resolved
        updated += 1

    return {"checked": checked, "updated": updated}


def _should_allow_structured_only_gap_fill_horizontal(
    filled_rows: List[Dict],
    template_headers: List[str],
    gap_cols: List[Tuple[int, str]],
    missing_cells: int,
    anchorable_targets: int,
) -> bool:
    if not filled_rows or not gap_cols:
        return False
    if anchorable_targets == 0 or missing_cells == 0:
        return False
    if len(gap_cols) > max(2, len(template_headers) // 3):
        return False
    if missing_cells > 4:
        return False
    row_limit = max(4, min(10, _LLM_GAP_FILL_MAX_HORIZONTAL_TARGETS // max(1, len(gap_cols))))
    if len(filled_rows) > row_limit and missing_cells > 2:
        return False
    return _rows_are_low_quality(filled_rows) or missing_cells <= 2


def _should_allow_structured_only_gap_fill_vertical(
    filled_cells: Optional[List[Dict]],
    template_fields: List[str],
    gap_fields: List[str],
) -> bool:
    if not gap_fields:
        return False
    if len(gap_fields) > 2:
        return False
    if len(template_fields) > 12 and len(gap_fields) > 1:
        return False
    named_filled = sum(1 for cell in (filled_cells or []) if _clean_value(cell.get("value", "")))
    return named_filled >= 1


def _should_use_llm_gap_fill_horizontal(
    db: Session,
    filled_rows: List[Dict],
    template_headers: List[str],
    gap_cols: List[Tuple[int, str]],
    doc_ids: list = None,
) -> bool:
    assessment = _assess_horizontal_gap_fill_strategy(db, filled_rows, template_headers, gap_cols, doc_ids)
    return bool(assessment.get("allow"))


def _should_use_llm_gap_fill_vertical(
    db: Session,
    template_fields: List[str],
    gap_fields: List[str],
    doc_ids: list = None,
    filled_cells: Optional[List[Dict]] = None,
) -> bool:
    if not gap_fields:
        return False
    if len(gap_fields) > max(3, len(template_fields) // 2):
        return False
    if _docs_are_structured_only(db, doc_ids):
        return _should_allow_structured_only_gap_fill_vertical(filled_cells, template_fields, gap_fields)
    return _docs_support_semantic_gap_fill(db, doc_ids)


def _build_horizontal_llm_gap_targets(
    filled_rows: List[Dict],
    template_headers: List[str],
    gap_cols: List[Tuple[int, str]],
) -> List[Dict[str, Any]]:
    if not filled_rows or not gap_cols:
        return []

    num_rows = max(len(filled_rows), 1)
    col_fill_rate: Dict[int, float] = {}
    for ci, _ in gap_cols:
        filled = sum(1 for row in filled_rows if _clean_value((row.get("cells", {}) or {}).get(str(ci), "")))
        col_fill_rate[ci] = filled / num_rows

    targets: List[Dict[str, Any]] = []
    for row in filled_rows:
        for ci, field_name in gap_cols:
            cells = row.get("cells", {}) or {}
            if _clean_value(cells.get(str(ci), "")):
                continue
            anchor_text, anchor_values = _build_row_anchor_context(row, template_headers, skip_col=ci)
            if not anchor_values:
                continue
            targets.append({
                "row": row,
                "col_idx": ci,
                "field_name": field_name,
                "anchor_text": anchor_text,
                "anchor_values": anchor_values,
                "fill_rate": col_fill_rate.get(ci, 0.0),
                "anchor_score": len(anchor_values),
            })

    targets.sort(key=lambda item: (-item["anchor_score"], -item["fill_rate"], item["row"].get("row_index", 0), item["col_idx"]))
    return targets[:_LLM_GAP_FILL_MAX_HORIZONTAL_TARGETS]


def _postprocess_horizontal_indicator_names(filled_rows: List[Dict], template_headers: List[str]) -> List[Dict]:
    """Fix 7: Clean indicator names with embedded numbers in horizontal fills.

    When LLM extracts from narrative text, it often puts full sentences as indicator names:
      e.g. '全年粮食产量70650万吨' instead of indicator='全年粮食产量', value='70650', unit='万吨'

    This function detects and splits such entries.
    """
    if not filled_rows or not template_headers:
        return filled_rows

    import re as _re

    # Find indicator name column index (first column or column named 指标/名称)
    indicator_col = None
    value_col = None
    unit_col = None
    for ci, h in enumerate(template_headers):
        hl = h.lower() if h else ""
        if any(kw in hl for kw in ("指标", "名称", "项目")) and indicator_col is None:
            indicator_col = ci
        if any(kw in hl for kw in ("数值", "数据", "值")) and value_col is None:
            value_col = ci
        if any(kw in hl for kw in ("单位", "计量")) and unit_col is None:
            unit_col = ci

    if indicator_col is None:
        return filled_rows  # No indicator column found

    # Pattern: Chinese text followed by number+unit (e.g. '全年粮食产量70650万吨')
    _EMBEDDED_NUM_RE = _re.compile(
        r'^(.{2,}?)'                              # indicator name (at least 2 chars)
        r'(\d[\d,.]*(?:\.\d+)?)'                   # numeric value
        r'(万亿元|亿元|万元|元|万公顷|万吨|万人|亿件|'
        r'万辆|亿片|万千瓦|亿千瓦时|万立方米|亿美元|'
        r'万套|万平方米|%|‰|个百分点)?'              # optional unit
        r'$'
    )

    cleaned_count = 0
    for row in filled_rows:
        cells = row.get("cells", {})
        if not cells:
            continue
        indicator = str(cells.get(str(indicator_col), "") or "").strip()
        if not indicator or len(indicator) < 8:
            continue

        m = _EMBEDDED_NUM_RE.match(indicator)
        if not m:
            continue

        name_part = m.group(1).strip()
        num_part = m.group(2).strip()
        unit_part = m.group(3) or ""

        # Only clean if the name part is reasonable (not too short, not all digits)
        if len(name_part) < 2 or name_part.isdigit():
            continue

        # Update indicator name
        cells[str(indicator_col)] = name_part

        # If value column is empty, fill it with the extracted number
        if value_col is not None:
            existing_val = str(cells.get(str(value_col), "") or "").strip()
            if not existing_val or existing_val == num_part:
                cells[str(value_col)] = num_part

        # If unit column is empty, fill it with the extracted unit
        if unit_col is not None and unit_part:
            existing_unit = str(cells.get(str(unit_col), "") or "").strip()
            if not existing_unit:
                cells[str(unit_col)] = unit_part

        cleaned_count += 1

    if cleaned_count:
        logger.info("Fix 7: Cleaned %d horizontal indicator names with embedded numbers", cleaned_count)

    return filled_rows


def _llm_fill_gaps_horizontal(db: Session, filled_rows: List[Dict], template_headers: List[str], doc_ids: list = None) -> List[Dict]:
    """Use the LLM to fill a small number of missing horizontal cells."""
    if not filled_rows or not template_headers:
        return filled_rows

    from services.llm_service import llm_service

    num_cols = len(template_headers)
    num_rows = len(filled_rows)
    col_fill_count = {str(ci): 0 for ci in range(num_cols)}
    for row in filled_rows:
        cells = row.get("cells", {}) or {}
        for ci_str, value in cells.items():
            if _clean_value(value):
                col_fill_count[ci_str] = col_fill_count.get(ci_str, 0) + 1

    gap_cols: List[Tuple[int, str]] = []
    for ci in range(num_cols):
        col_name = template_headers[ci]
        if _normalize_header(col_name) in {"\u5e8f\u53f7", "\u7f16\u53f7", "\u5e8f", "#", "no"}:
            continue
        fill_rate = col_fill_count.get(str(ci), 0) / max(num_rows, 1)
        if fill_rate < 1.0:
            gap_cols.append((ci, col_name))

    if not gap_cols:
        logger.info("LLM gap fill: rows already complete, skip semantic fill")
        return filled_rows

    assessment = _assess_horizontal_gap_fill_strategy(db, filled_rows, template_headers, gap_cols, doc_ids)
    if not assessment.get("allow"):
        logger.info(
            "LLM gap fill: skip semantic fill, reason=%s gap_cols=%s gap_ratio=%s",
            assessment.get("reason"),
            assessment.get("gap_column_count"),
            assessment.get("gap_ratio"),
        )
        return filled_rows

    all_text = _collect_source_text(db, doc_ids)
    if not all_text:
        return filled_rows

    text_segments = _split_source_text_segments(all_text)
    targets = _build_horizontal_llm_gap_targets(filled_rows, template_headers, gap_cols)
    if not targets:
        return filled_rows

    deadline = time.time() + _LLM_GAP_FILL_TOTAL_BUDGET_SECONDS
    attempted_count = 0
    filled_count = 0

    for target in targets:
        remaining = deadline - time.time()
        if remaining <= _LLM_GAP_FILL_MIN_REMAINING_SECONDS:
            logger.info("LLM gap fill: budget exhausted, keep current best result")
            return filled_rows

        row = target["row"]
        ci = int(target["col_idx"])
        ci_str = str(ci)
        cells = row.get("cells", {}) or {}
        if _clean_value(cells.get(ci_str, "")):
            continue

        context_text = _select_relevant_gap_context(
            text_segments,
            target["field_name"],
            anchor_text=target["anchor_text"],
            anchor_values=target["anchor_values"],
        )
        if not context_text:
            continue

        attempted_count += 1
        candidates = llm_service.extract_field_candidates(
            target["field_name"],
            context_text,
            anchor_text=target["anchor_text"],
            max_candidates=3,
            timeout_seconds=min(_LLM_GAP_FILL_CALL_TIMEOUT_SECONDS, max(0.5, remaining)),
        )
        value = _resolve_llm_candidate_value(
            target["field_name"],
            candidates,
            context_text,
            target["anchor_text"],
            deadline,
        )
        if not value:
            continue

        cells[ci_str] = _clean_value(value)
        row["cells"] = cells
        filled_count += 1

    logger.info("LLM gap fill: completed %s/%s targeted cell fills", filled_count, attempted_count)
    return filled_rows


def _llm_fill_gaps_vertical(db: Session, filled_cells: List[Dict], template_fields: List[str],
                            field_rows: Dict, doc_ids: list = None) -> List[Dict]:
    """Use the LLM to fill a small number of missing vertical fields."""
    if not template_fields:
        return filled_cells

    from services.llm_service import llm_service

    filled_field_names = {c.get("field_name") for c in filled_cells if _clean_value(c.get("value", ""))}
    gap_fields = [f for f in template_fields if f not in filled_field_names and _normalize_header(f) not in {"\u5e8f\u53f7", "\u7f16\u53f7"}]

    if not gap_fields:
        return filled_cells

    if not _should_use_llm_gap_fill_vertical(db, template_fields, gap_fields, doc_ids, filled_cells=filled_cells):
        logger.info("LLM gap fill (vertical): current issue looks structural, skip semantic fill")
        return filled_cells

    docs = _get_selected_docs(db, doc_ids)
    all_text = "\n".join(d.text_content[:12000] for d in docs if d.text_content)
    if not all_text:
        return filled_cells

    text_segments = _split_source_text_segments(all_text)
    deadline = time.time() + _LLM_GAP_FILL_TOTAL_BUDGET_SECONDS

    for field_name in gap_fields[:_LLM_GAP_FILL_MAX_VERTICAL_FIELDS]:
        remaining = deadline - time.time()
        if remaining <= _LLM_GAP_FILL_MIN_REMAINING_SECONDS:
            logger.info("LLM gap fill (vertical): budget exhausted, degrade early")
            return filled_cells

        context_text = _select_relevant_gap_context(text_segments, field_name, max_segments=4)
        if not context_text:
            continue

        candidates = llm_service.extract_field_candidates(
            field_name,
            context_text,
            max_candidates=3,
            timeout_seconds=min(_LLM_GAP_FILL_CALL_TIMEOUT_SECONDS, max(0.5, remaining)),
        )
        value = _resolve_llm_candidate_value(field_name, candidates, context_text, "", deadline)
        if not value:
            continue

        ri = field_rows.get(field_name, -1)
        if ri >= 0:
            filled_cells.append({"row": ri, "col": 1, "value": _clean_value(value), "field_name": field_name})

    return filled_cells

# ============================================================
# 閺嶇绺炬繅顐㈠晸閺堝秴濮?
# ============================================================

class TableFillService:
    """Template filling service."""

    def preview_fill_strategy(
        self,
        template_filename: str,
        template_structure: Dict[str, Any],
        source_contexts: List[Dict[str, Any]],
        constraint_result: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        sheets = template_structure.get("sheets", []) or template_structure.get("tables", []) or []
        template_headers = [
            str(header.get("name", "") or "").strip()
            for sheet in sheets
            for header in (sheet.get("headers", []) or [])
            if isinstance(header, dict) and str(header.get("name", "") or "").strip()
        ]
        source_tables: List[Dict[str, Any]] = []
        source_file_types: List[str] = []
        for context in source_contexts or []:
            file_type = str(context.get("file_type", "") or "").lower()
            if file_type:
                source_file_types.append(file_type)
            for table in context.get("tables", []) or []:
                source_tables.append(
                    {
                        "headers": list(table.get("headers", []) or []),
                        "rows": list(table.get("rows", []) or []),
                        "row_count": int(table.get("row_count", len(table.get("rows", []) or [])) or 0),
                        "filename": str(context.get("filename", "") or ""),
                    }
                )
        preview = _build_fill_strategy_preview(template_filename, template_headers, source_tables, source_file_types)
        return _apply_constraint_preview(preview, constraint_result)

    def _estimate_horizontal_column_count(self, sheet: Dict) -> int:
        headers = sheet.get("headers", []) or []
        if headers:
            return max(1, len(headers))

        rows = sheet.get("rows", []) or []
        if rows:
            return max(1, max(len(row) for row in rows if isinstance(row, list)) if rows else 1)

        max_col = sheet.get("max_col")
        if max_col:
            return max(1, int(max_col))
        return 1

    def _infer_horizontal_capacity(self, sheet: Dict) -> Optional[int]:
        """Infer horizontal template capacity.

        For xlsx templates we keep auto-expansion behavior.
        For docx templates, allow auto-expansion with an adaptive safety cap:
        keep a minimum floor for normal cases, scale by total cell budget for
        wide tables, and never exceed a hard upper bound.
        """
        if sheet.get("max_row") is not None and sheet.get("max_col") is not None:
            return None

        orientation = str(sheet.get("orientation", "horizontal") or "horizontal").lower()
        if orientation == "horizontal":
            column_count = self._estimate_horizontal_column_count(sheet)
            adaptive_limit = max(
                DOCX_HORIZONTAL_AUTO_EXPAND_LIMIT,
                DOCX_HORIZONTAL_AUTO_EXPAND_CELL_BUDGET // max(1, column_count),
            )
            return min(DOCX_HORIZONTAL_AUTO_EXPAND_HARD_LIMIT, adaptive_limit)
        return None

    def fill_template(
        self,
        db: Session,
        template_path: str,
        template_filename: str,
        doc_ids: list = None,
        fill_strategy: str = "auto",
        header_match_mode: str = "expanded",
        constraint_result: Optional[Dict[str, Any]] = None,
        pre_parsed_template_structure: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        start_time = time.time()
        fill_result: Dict[str, Any] = {"sheets": [], "warnings": []}
        record: Optional[TableFillRecord] = _start_fill_record(db, template_filename, doc_ids or [])
        error_stage = "parse_template"

        try:
            ext = Path(template_path).suffix.lower()
            if pre_parsed_template_structure is not None:
                template_structure = pre_parsed_template_structure
            else:
                parser = get_parser(template_path)
                template_structure = parser.get_template_structure(template_path)
            target_model = build_template_fill_target_model(template_structure)

            sheets = template_structure.get("sheets", [])
            if not sheets:
                sheets = template_structure.get("tables", [])

            for sheet_index, sheet in enumerate(sheets):
                model_sheet = next(
                    (item for item in target_model.get("sheets", []) if int(item.get("index", -1)) == sheet_index),
                    None,
                )
                if model_sheet:
                    sheet["core_fields"] = list(model_sheet.get("core_fields", []) or [])
                    sheet["optional_fields"] = list(model_sheet.get("optional_fields", []) or [])

            template_headers = [
                (str(h.get("name", "") or "").strip() if isinstance(h, dict) else str(h or "").strip())
                for sheet in sheets
                for h in (sheet.get("headers", []) or [])
                if (str(h.get("name", "") or "").strip() if isinstance(h, dict) else str(h or "").strip())
                and (
                    not sheet.get("core_fields")
                    or (str(h.get("name", "") or "").strip() if isinstance(h, dict) else str(h or "").strip()) in set(sheet.get("core_fields", []) or [])
                )
            ]
            error_stage = "resolve_sources"
            effective_doc_ids = _resolve_effective_doc_ids(db, template_filename, template_headers, doc_ids, template_ext=ext)
            record.source_doc_ids = _json_doc_ids(effective_doc_ids)
            db.commit()
            active_constraint = bool(constraint_result and constraint_result.get("active"))
            parsed_constraint = dict((constraint_result or {}).get("parsed", {}) or {})
            constraint_conflict = (constraint_result or {}).get("conflict") or {}
            if active_constraint and constraint_conflict and str(parsed_constraint.get("merge_policy", "") or "").lower() == "combine_all_matching":
                # Auto-resolve conflict by applying the recommended option.
                # The conflict dialog is designed for interactive UI; when no
                # execution_plan is provided (one-shot API), degrade gracefully
                # to the recommended strategy instead of hard-failing.
                recommended_id = str(constraint_conflict.get("recommended_option_id", "auto") or "auto")
                resolved = False
                for option in constraint_conflict.get("options", []):
                    if str(option.get("id", "") or "") == recommended_id and option.get("action") != "cancel":
                        parsed_constraint["merge_policy"] = str(option.get("merge_policy", "auto") or "auto")
                        parsed_constraint["preserve_matches"] = recommended_id
                        resolved = True
                        break
                if not resolved:
                    parsed_constraint["merge_policy"] = "auto"
                    parsed_constraint["preserve_matches"] = "auto"
                constraint_result["parsed"] = parsed_constraint
                constraint_result["conflict"] = None
                constraint_conflict = {}
                logger.info(
                    "Auto-resolved constraint conflict for template=%s: degraded merge_policy to %s",
                    template_filename,
                    parsed_constraint["merge_policy"],
                )
            prefer_text_first = _should_try_text_first(db, effective_doc_ids)
            selected_docs = _get_selected_docs(db, effective_doc_ids)
            prefer_structured_sources = _template_prefers_structured_sources(template_filename, template_headers, ext)
            generic_template_name = _looks_generic_template_filename(template_filename)
            active_heavy_extraction = _has_active_heavy_extraction(db, exclude_doc_ids=effective_doc_ids)
            structured_doc_ids = [
                doc.id for doc in selected_docs if str(doc.file_type or "").lower() in {"xlsx", "xls"}
            ]
            primary_source_doc_ids = effective_doc_ids
            deferred_source_doc_ids: List[int] = []
            if structured_doc_ids and len(structured_doc_ids) < len(selected_docs):
                primary_source_doc_ids = structured_doc_ids
                deferred_source_doc_ids = [doc.id for doc in selected_docs if doc.id not in structured_doc_ids]

            _add_fill_operation_log(
                db,
                "fill_start",
                template_filename,
                f"fill record={record.id}; source_doc_ids={effective_doc_ids}",
                status="success",
            )

            avoid_deferred_heavy_tables = bool(
                deferred_source_doc_ids
                and prefer_structured_sources
                and (generic_template_name or active_heavy_extraction)
            )
            if avoid_deferred_heavy_tables:
                logger.info(
                    "Deferring narrative reparsing for template=%s due to structured-source priority (generic=%s, active_heavy=%s)",
                    template_filename,
                    generic_template_name,
                    active_heavy_extraction,
                )

            primary_source_tables_cache: Optional[List[Dict]] = None
            full_source_tables_cache: Optional[List[Dict]] = None

            def ensure_primary_source_tables() -> List[Dict]:
                nonlocal primary_source_tables_cache
                if primary_source_tables_cache is None:
                    primary_source_tables_cache = _get_source_table_data(db, primary_source_doc_ids)
                    primary_source_tables_cache, _ = _prepare_source_tables_for_constraints(
                        primary_source_tables_cache,
                        template_headers,
                        constraint_result=constraint_result,
                        fill_strategy=fill_strategy,
                        header_match_mode=header_match_mode,
                    )
                    logger.info(
                        "Loaded %s primary structured source tables for docs %s",
                        len(primary_source_tables_cache),
                        primary_source_doc_ids,
                    )
                return primary_source_tables_cache

            def ensure_all_source_tables() -> List[Dict]:
                nonlocal full_source_tables_cache
                if full_source_tables_cache is None:
                    if avoid_deferred_heavy_tables:
                        full_source_tables_cache = ensure_primary_source_tables()
                    elif not deferred_source_doc_ids or primary_source_doc_ids == effective_doc_ids:
                        full_source_tables_cache = ensure_primary_source_tables()
                    else:
                        deferred_tables = _get_source_table_data(db, deferred_source_doc_ids)
                        combined_tables = ensure_primary_source_tables() + deferred_tables
                        full_source_tables_cache, _ = _prepare_source_tables_for_constraints(
                            combined_tables,
                            template_headers,
                            constraint_result=constraint_result,
                            fill_strategy=fill_strategy,
                            header_match_mode=header_match_mode,
                        )
                        logger.info(
                            "Expanded structured source tables with deferred docs %s (+%s tables)",
                            deferred_source_doc_ids,
                            len(deferred_tables),
                        )
                return full_source_tables_cache

            def compute_sheet_fill(sheet: Dict[str, Any], thread_db: Optional[Session] = None) -> Dict[str, Any]:
                """Compute fill for a single sheet. Accepts optional thread_db for parallel execution."""
                _db = thread_db or db
                orientation = sheet.get("orientation", "horizontal")
                headers = [h["name"] for h in sheet.get("headers", [])]

                if orientation == "vertical":
                    source_tables = [] if prefer_text_first else ensure_primary_source_tables()
                    sheet_fill = self._fill_vertical(_db, sheet, source_tables, effective_doc_ids)
                    if prefer_text_first and not sheet_fill.get("filled_cells"):
                        sheet_fill = self._fill_vertical(_db, sheet, ensure_all_source_tables(), effective_doc_ids)
                    elif deferred_source_doc_ids and not sheet_fill.get("filled_cells"):
                        richer_fill = self._fill_vertical(_db, sheet, ensure_all_source_tables(), effective_doc_ids)
                        if len(richer_fill.get("filled_cells", [])) > len(sheet_fill.get("filled_cells", [])):
                            sheet_fill = richer_fill
                    return sheet_fill

                max_rows = self._infer_horizontal_capacity(sheet)
                grouped_template = _looks_like_grouped_city_template(headers)
                effective_sheet_fill_strategy = fill_strategy
                if active_constraint:
                    _, effective_sheet_fill_strategy = _prepare_source_tables_for_constraints(
                        [],
                        headers,
                        constraint_result=constraint_result,
                        fill_strategy=fill_strategy,
                        header_match_mode=header_match_mode,
                    )
                source_tables = ensure_primary_source_tables() if (grouped_template or not prefer_text_first) else []
                sheet_fill = self._fill_horizontal(
                    _db,
                    sheet,
                    source_tables,
                    effective_doc_ids,
                    max_rows=max_rows,
                    fill_strategy=effective_sheet_fill_strategy,
                    header_match_mode=header_match_mode,
                    constraint_result=constraint_result,
                )
                if (not grouped_template) and prefer_text_first and (
                    not sheet_fill.get("filled_rows") or _rows_are_low_quality(sheet_fill.get("filled_rows", []))
                ):
                    richer_fill = self._fill_horizontal(
                        _db,
                        sheet,
                        ensure_all_source_tables(),
                        effective_doc_ids,
                        max_rows=max_rows,
                        fill_strategy=effective_sheet_fill_strategy,
                        header_match_mode=header_match_mode,
                        constraint_result=constraint_result,
                    )
                    if _rows_score(richer_fill.get("filled_rows", [])) > _rows_score(sheet_fill.get("filled_rows", [])):
                        sheet_fill = richer_fill
                elif deferred_source_doc_ids and (
                    not sheet_fill.get("filled_rows") or _rows_are_low_quality(sheet_fill.get("filled_rows", []))
                ):
                    richer_fill = self._fill_horizontal(
                        _db,
                        sheet,
                        ensure_all_source_tables(),
                        effective_doc_ids,
                        max_rows=max_rows,
                        fill_strategy=effective_sheet_fill_strategy,
                        header_match_mode=header_match_mode,
                        constraint_result=constraint_result,
                    )
                    if _rows_score(richer_fill.get("filled_rows", [])) > _rows_score(sheet_fill.get("filled_rows", [])):
                        sheet_fill = richer_fill
                return sheet_fill

            def finalize_sheet_fill(sheet: Dict[str, Any], sheet_fill: Dict[str, Any]) -> None:
                sheet_name = sheet.get("name", str(sheet.get("index", 0)))
                sheet_required, sheet_requirement_reason = _resolve_sheet_required_for_docs(db, sheet, effective_doc_ids)
                sheet_fill["sheet_name"] = sheet_name
                sheet_fill["required"] = sheet_required
                sheet_fill["header_row"] = int(sheet.get("header_row", 0) or 0)
                template_data_rows_count = int(sheet.get("data_rows_count", 0) or 0)
                if (
                    not template_data_rows_count
                    and str(sheet.get("orientation", "horizontal") or "horizontal").lower() == "horizontal"
                ):
                    template_data_rows_count = _sheet_horizontal_template_capacity(sheet)
                sheet_fill["template_data_rows_count"] = template_data_rows_count
                fill_result["sheets"].append(sheet_fill)

                for diagnostic in sheet_fill.get("diagnostics", []) or []:
                    message = str(diagnostic.get("message", "") or "").strip()
                    if not message:
                        continue
                    warning_payload = {
                        "sheet_name": sheet_name,
                        "code": str(diagnostic.get("code", "") or ""),
                        "message": message,
                        "required": sheet_required,
                    }
                    for key in ("matched_columns", "fillable_columns", "missing_columns", "missing_ratio", "missing_field_names"):
                        if key in diagnostic:
                            warning_payload[key] = diagnostic.get(key)
                    fill_result["warnings"].append(warning_payload)

                blocking = next(
                    (diag for diag in (sheet_fill.get("diagnostics", []) or []) if bool(diag.get("blocking"))),
                    None,
                )
                if blocking:
                    if not sheet_required:
                        fill_result["warnings"].append(
                            {
                                "sheet_name": sheet_name,
                                "code": "optional_section_low_coverage",
                                "message": f"{sheet_name or '当前区块'} 覆盖不足，已保留其余结果",
                                "required": False,
                                "reason": sheet_requirement_reason or "",
                            }
                        )
                        return
                    fill_result["warnings"].append(
                        {
                            "sheet_name": sheet_name,
                            "code": "fill_validation_failed",
                            "message": str(blocking.get("message", "") or "模板字段覆盖不足，未生成结果"),
                            "required": True,
                        }
                    )
                    raise TableFillGuardError(
                        str(blocking.get("message", "") or "模板字段覆盖不足，未生成结果"),
                        error_stage="fill_validation",
                        fill_result=fill_result,
                        coverage_summary=_build_fill_coverage_summary(fill_result),
                    )

            error_stage = "fill_sheets"
            docx_horizontal_groups = _build_docx_horizontal_pagination_groups(sheets) if ext == ".docx" else {}
            consumed_docx_group_indices: Set[int] = set()

            # ── 方案B: Classify sheets into parallel vs sequential ──
            parallel_tasks: List[Tuple[int, Dict[str, Any]]] = []  # (sheet_index, sheet)
            sequential_tasks: List[Tuple[int, Dict[str, Any], Optional[List[int]]]] = []  # (idx, sheet, group_indices)

            for sheet_index, sheet in enumerate(sheets):
                if sheet_index in consumed_docx_group_indices:
                    continue

                orientation = sheet.get("orientation", "horizontal")
                sheet_name = sheet.get("name", str(sheet.get("index", 0)))
                headers = [h["name"] for h in sheet.get("headers", [])]

                if not headers:
                    fill_result["sheets"].append({"sheet_name": sheet_name, "filled_rows": [], "orientation": orientation})
                    continue

                group_indices = docx_horizontal_groups.get(sheet_index, [])
                if group_indices:
                    # DOCX pagination groups must stay sequential (data dependency)
                    sequential_tasks.append((sheet_index, sheet, group_indices))
                    consumed_docx_group_indices.update(group_indices[1:])
                else:
                    parallel_tasks.append((sheet_index, sheet))

            # ── 方案B: Execute parallel sheet fills ──
            _PARALLEL_SHEET_THRESHOLD = 2  # Only parallelize when ≥2 independent sheets
            _MAX_SHEET_WORKERS = 4
            parallel_results: Dict[int, Dict[str, Any]] = {}

            if len(parallel_tasks) >= _PARALLEL_SHEET_THRESHOLD:
                # Pre-compute shared read-only data before threading
                ensure_primary_source_tables()
                ensure_all_source_tables()

                from concurrent.futures import ThreadPoolExecutor, as_completed as _as_completed
                from database import SessionLocal as _SessionLocal

                num_workers = min(_MAX_SHEET_WORKERS, len(parallel_tasks))
                logger.info(
                    "Parallel sheet fill: %d sheets with %d workers (doc_ids=%s)",
                    len(parallel_tasks), num_workers, effective_doc_ids,
                )

                def _fill_sheet_worker(task: Tuple[int, Dict[str, Any]]) -> Tuple[int, Dict[str, Any]]:
                    idx, sheet = task
                    thread_db = _SessionLocal()
                    try:
                        return idx, compute_sheet_fill(sheet, thread_db=thread_db)
                    except Exception as exc:
                        logger.error("Parallel sheet fill failed for sheet %s: %s", idx, exc)
                        return idx, {"filled_cells": [], "filled_rows": [], "orientation": sheet.get("orientation", "horizontal"), "error": str(exc)}
                    finally:
                        thread_db.close()

                with ThreadPoolExecutor(max_workers=num_workers) as executor:
                    futures = {executor.submit(_fill_sheet_worker, task): task for task in parallel_tasks}
                    for future in _as_completed(futures):
                        idx, result = future.result()
                        parallel_results[idx] = result

                logger.info("Parallel sheet fill completed: %d sheets", len(parallel_results))
            else:
                # Single sheet or no parallelization needed
                for idx, sheet in parallel_tasks:
                    parallel_results[idx] = compute_sheet_fill(sheet)

            # ── Merge results in original sheet order ──
            # First handle sequential tasks (DOCX groups)
            for sheet_index, sheet, group_indices in sequential_tasks:
                group_sheets = [sheets[gi] for gi in group_indices]
                base_fill = compute_sheet_fill(sheet)
                if base_fill.get("filled_rows"):
                    paginated_fills = _paginate_horizontal_fill_across_containers(base_fill, group_sheets)
                else:
                    paginated_fills = [dict(base_fill) for _ in group_sheets]
                for group_sheet, group_fill in zip(group_sheets, paginated_fills):
                    finalize_sheet_fill(group_sheet, group_fill)

            # Then merge parallel results in order
            for sheet_index, sheet in sorted(parallel_tasks, key=lambda t: t[0]):
                if sheet_index in parallel_results:
                    logger.info(
                        f"Filling sheet={sheet.get('name', sheet_index)}, "
                        f"orientation={sheet.get('orientation')}, doc_ids={effective_doc_ids}"
                    )
                    finalize_sheet_fill(sheet, parallel_results[sheet_index])

            # ── Multi-source secondary fill pass ──────────────────
            # When there are deferred sources (e.g. docx while xlsx was primary),
            # fill them into additional sheet(s) so no source data is silently dropped.
            if deferred_source_doc_ids and not avoid_deferred_heavy_tables and ext == ".xlsx":
                try:
                    deferred_tables = _get_source_table_data(db, deferred_source_doc_ids)
                    if deferred_tables:
                        deferred_tables, _ = _prepare_source_tables_for_constraints(
                            deferred_tables,
                            template_headers,
                            constraint_result=constraint_result,
                            fill_strategy=fill_strategy,
                            header_match_mode=header_match_mode,
                        )
                    deferred_docs = [
                        doc for doc in selected_docs if doc.id in deferred_source_doc_ids
                    ]
                    deferred_doc_name = ", ".join(
                        doc.filename for doc in deferred_docs
                    )[:40] if deferred_docs else "补充数据"
                    # Try to fill using the same template structure
                    deferred_sheet_fill = self._fill_horizontal(
                        db,
                        sheets[0],  # use same template sheet structure
                        deferred_tables,
                        deferred_source_doc_ids,
                        max_rows=None,
                        fill_strategy=fill_strategy,
                        header_match_mode=header_match_mode,
                        constraint_result=constraint_result,
                    )
                    if deferred_sheet_fill.get("filled_rows"):
                        deferred_sheet_name = f"补充数据（{deferred_doc_name}）"
                        deferred_sheet_fill["sheet_name"] = deferred_sheet_name
                        deferred_sheet_fill["is_deferred_source"] = True
                        deferred_sheet_fill["header_row"] = 0
                        deferred_sheet_fill["template_data_rows_count"] = 0
                        fill_result["sheets"].append(deferred_sheet_fill)
                        logger.info(
                            "Appended deferred source sheet %r with %d rows from docs %s",
                            deferred_sheet_name,
                            len(deferred_sheet_fill["filled_rows"]),
                            deferred_source_doc_ids,
                        )
                except Exception as e:
                    logger.warning("Deferred source fill failed (non-fatal): %s", e)


            error_stage = "write_output"
            output_filename = _build_output_filename(template_filename)
            output_path = str(OUTPUT_DIR / output_filename)

            if ext == ".xlsx":
                self._write_xlsx(template_path, output_path, fill_result)
            elif ext == ".docx":
                self._write_docx(template_path, output_path, fill_result)

            elapsed = time.time() - start_time
            _complete_fill_record(
                db,
                record,
                output_filename=output_filename,
                output_path=output_path,
                fill_result=fill_result,
                response_time=elapsed,
            )

            total = sum(len(s.get("filled_rows", [])) + len(s.get("filled_cells", [])) for s in fill_result["sheets"])
            _add_fill_operation_log(
                db,
                "fill_complete",
                template_filename,
                f"fill record={record.id}; source_doc_ids={effective_doc_ids}; output={output_filename}",
                status="success",
                result_count=total,
                duration=round(elapsed, 2),
            )
            logger.info(f"Table fill completed: {total} items, {elapsed:.2f}s")

            return {
                "id": record.id,
                "template_filename": template_filename,
                "output_filename": output_filename,
                "fill_data": fill_result,
                "response_time": round(elapsed, 2),
                "status": "completed"
            }
        except Exception as exc:
            elapsed = time.time() - start_time
            fill_error_stage = error_stage
            coverage_summary = _build_fill_coverage_summary(fill_result)
            if isinstance(exc, TableFillGuardError):
                fill_error_stage = exc.error_stage or fill_error_stage
                if exc.fill_result:
                    fill_result = exc.fill_result
                coverage_summary = exc.coverage_summary or coverage_summary

            _fail_fill_record(
                db,
                record,
                error_stage=fill_error_stage,
                error_message=str(exc),
                fill_result=fill_result,
                coverage_summary=coverage_summary,
                response_time=elapsed,
            )
            _add_fill_operation_log(
                db,
                "fill_error",
                template_filename,
                f"fill record={(record.id if record else '')}; stage={fill_error_stage}; error={str(exc)[:300]}",
                status="error",
                duration=round(elapsed, 2),
            )
            raise

    def _fill_horizontal(
        self,
        db: Session,
        sheet: Dict,
        source_tables: List[Dict],
        doc_ids: list,
        max_rows: Optional[int] = None,
        fill_strategy: str = "auto",
        header_match_mode: str = "expanded",
        constraint_result: Optional[Dict[str, Any]] = None,
    ) -> Dict:
        """Fill a horizontal template using tables, text extraction, OCR recovery, and LLM gap fill."""
        template_headers = [h["name"] for h in sheet.get("headers", [])]
        fill_targets = _get_sheet_fill_targets(sheet)
        core_fields = fill_targets.get("core_fields") or template_headers
        filled_rows: List[Dict] = []
        diagnostics: List[Dict[str, Any]] = []
        effective_constraint_result = _merge_constraint_results(
            constraint_result,
            ((sheet.get("section_context") or {}).get("local_constraints") or {}),
        )
        effective_constraint_result = _refine_constraint_result_for_sheet_context(
            sheet,
            source_tables,
            effective_constraint_result,
        )
        source_tables, fill_strategy = _prepare_source_tables_for_constraints(
            source_tables,
            template_headers,
            constraint_result=effective_constraint_result,
            fill_strategy=fill_strategy,
            header_match_mode=header_match_mode,
        )
        structured_only_docs = _docs_are_structured_only(db, doc_ids)
        structured_rows_selected = False
        structured_match_fillable_columns = 0
        structured_expected_rows = 0

        if max_rows is not None and max_rows <= 0:
            return {"filled_rows": [], "orientation": "horizontal", "max_rows": 0}

        # Strategy A: direct structured tables
        if source_tables:
            if _looks_like_grouped_city_template(template_headers):
                grouped_best_rows: List[Dict] = []
                for src in source_tables:
                    src_headers = src.get("headers", []) or []
                    if not _looks_like_grouped_city_template(src_headers):
                        continue

                    src_index_by_header = {
                        _normalize_header(str(header or "")): idx
                        for idx, header in enumerate(src_headers)
                        if str(header or "").strip()
                    }
                    mapped_rows: List[Dict] = []
                    saw_data = False
                    for src_row in src.get("rows", []) or []:
                        cells: Dict[str, str] = {}
                        for target_idx, header in enumerate(template_headers):
                            source_idx = src_index_by_header.get(_normalize_header(header))
                            if source_idx is None or source_idx >= len(src_row):
                                continue
                            value = _clean_value(src_row[source_idx] if source_idx < len(src_row) else "")
                            if value:
                                cells[str(target_idx)] = value
                        if cells:
                            saw_data = True
                            mapped_rows.append({"row_index": len(mapped_rows), "cells": cells})
                        elif saw_data:
                            break

                    if _rows_score(mapped_rows) > _rows_score(grouped_best_rows):
                        grouped_best_rows = mapped_rows

                if grouped_best_rows:
                    filled_rows = grouped_best_rows

            if not filled_rows:
                min_cols = _min_required_mapped_columns(template_headers)
                partial_min_cols = max(4, int(_count_fillable_template_columns(template_headers) * 0.35 + 0.999))
                best_src = None
                best_map: Dict[int, int] = {}
                best_attempt_src = None
                best_attempt_map: Dict[int, int] = {}
                for src in source_tables:
                    col_map = _find_best_column_mapping(
                        src["headers"],
                        template_headers,
                        source_rows=src.get("rows", []),
                        header_match_mode=header_match_mode,
                    )
                    if best_attempt_src is None or len(col_map) > len(best_attempt_map):
                        best_attempt_src = src
                        best_attempt_map = col_map
                    if len(col_map) >= min_cols and (
                        len(col_map) > len(best_map)
                        or (len(col_map) == len(best_map) and best_src is None)
                        or (
                            len(col_map) == len(best_map)
                            and best_src is not None
                            and len(src.get("rows", [])) > len(best_src.get("rows", []))
                        )
                    ):
                        best_src = src
                        best_map = col_map

                selected_src = best_src
                selected_map = best_map
                partial_fill_selected = False
                if (
                    not selected_src
                    and str(fill_strategy or "auto").lower() == "partial_fill"
                    and best_attempt_src is not None
                    and len(best_attempt_map) >= partial_min_cols
                ):
                    selected_src = best_attempt_src
                    selected_map = best_attempt_map
                    partial_fill_selected = True

                if selected_src and selected_map:
                    logger.info(f"Strategy A matched {len(selected_map)}/{len(template_headers)} columns")
                    source_rows = _collapse_timeseries_rows_for_template(
                        selected_src["headers"],
                        selected_src["rows"],
                        selected_map,
                        template_headers,
                        fill_strategy=fill_strategy,
                    )
                    if len(source_rows) != len(selected_src["rows"]):
                        logger.info(
                            "Collapsed time-series source rows from %s to %s for template headers %s",
                            len(selected_src["rows"]),
                            len(source_rows),
                            template_headers,
                        )

                    structured_match_fillable_columns = sum(
                        1
                        for ti in selected_map.values()
                        if 0 <= ti < len(template_headers) and not _is_identifier_like_header(template_headers[ti])
                    )
                    structured_expected_rows = len(source_rows)

                    for src_row in source_rows:
                        cells = {}
                        for si, ti in selected_map.items():
                            if si < len(src_row):
                                v = _clean_value(src_row[si])
                                if v:
                                    cells[str(ti)] = v
                        if cells:
                            filled_rows.append({"row_index": len(filled_rows), "cells": cells})

                    structured_rows_selected = bool(filled_rows)

                    # --- Column Gap Supplement: fill uncovered template columns from secondary source tables ---
                    if filled_rows and len(source_tables) > 1:
                        covered_cols = set(selected_map.values())
                        uncovered_template_cols = [
                            ti for ti in range(len(template_headers))
                            if ti not in covered_cols
                            and not _is_identifier_like_header(template_headers[ti])
                        ]
                        for other_src in source_tables:
                            if not uncovered_template_cols:
                                break
                            if other_src is selected_src:
                                continue
                            other_map = _find_best_column_mapping(
                                other_src["headers"],
                                template_headers,
                                source_rows=other_src.get("rows", []),
                                header_match_mode=header_match_mode,
                            )
                            supplement_map = {
                                si: ti for si, ti in other_map.items()
                                if ti in uncovered_template_cols
                            }
                            if not supplement_map:
                                continue
                            other_rows = _collapse_timeseries_rows_for_template(
                                other_src["headers"],
                                other_src["rows"],
                                other_map,
                                template_headers,
                                fill_strategy=fill_strategy,
                            )
                            supplemented_count = 0
                            for row_idx, fill_row in enumerate(filled_rows):
                                if row_idx >= len(other_rows):
                                    break
                                row_cells = fill_row.get("cells", {})
                                for si, ti in supplement_map.items():
                                    col_key = str(ti)
                                    if col_key not in row_cells and si < len(other_rows[row_idx]):
                                        v = _clean_value(other_rows[row_idx][si])
                                        if v:
                                            row_cells[col_key] = v
                                            supplemented_count += 1
                            if supplemented_count:
                                covered_cols.update(supplement_map.values())
                                uncovered_template_cols = [
                                    c for c in uncovered_template_cols
                                    if c not in supplement_map.values()
                                ]
                                logger.info(
                                    "Column gap supplement from secondary source: +%d cols (%d cells), remaining uncovered: %d",
                                    len(supplement_map), supplemented_count, len(uncovered_template_cols),
                                )

                    if partial_fill_selected:
                        diagnostics.append(
                            {
                                "code": "partial_fill_selected",
                                "message": "当前数据只能覆盖部分模板字段，系统已按已识别字段先生成结果。",
                                "matched_columns": structured_match_fillable_columns,
                                "fillable_columns": _count_fillable_template_columns(template_headers),
                                "missing_columns": max(0, _count_fillable_template_columns(template_headers) - structured_match_fillable_columns),
                                "missing_field_names": [
                                    str(template_headers[idx] or "").strip()
                                    for idx in range(len(template_headers))
                                    if idx not in set(selected_map.values())
                                    and str(template_headers[idx] or "").strip()
                                    and not _is_identifier_like_header(template_headers[idx])
                                ][:12],
                            }
                        )

                elif best_attempt_src is not None:
                    matched_fillable_columns = sum(
                        1
                        for ti in best_attempt_map.values()
                        if 0 <= ti < len(template_headers) and not _is_identifier_like_header(template_headers[ti])
                    )
                    attempt_diagnostic = _build_schema_alignment_diagnostic(
                        template_headers,
                        matched_fillable_columns,
                        matched_template_indices=set(best_attempt_map.values()),
                        source_filename=str(best_attempt_src.get("filename", "") or ""),
                    )
                    if attempt_diagnostic.get("missing_ratio", 0.0) > _SCHEMA_ALIGNMENT_FAILURE_MISSING_RATIO:
                        diagnostics.append(attempt_diagnostic)

        if not filled_rows:
            # Strategy B: legacy text record parsing
            filled_rows = _get_records_from_text(db, template_headers, doc_ids)
            if filled_rows:
                logger.info(f"Strategy B legacy text parsing produced {len(filled_rows)} rows")
            # Strategy C: extracted data — complementary (also runs when B results are low quality)
            if not filled_rows or _rows_are_low_quality(filled_rows):
                ed_rows = _get_records_from_extracted_data(db, template_headers, doc_ids)
                if ed_rows:
                    if not filled_rows or _rows_score(ed_rows) > _rows_score(filled_rows):
                        filled_rows = ed_rows
                        logger.info(f"Strategy C extracted-data produced {len(filled_rows)} rows (replaced low-quality B)")
                    else:
                        logger.info(f"Strategy C extracted-data produced {len(ed_rows)} rows but B was better")

        if (not filled_rows) or _rows_are_low_quality(filled_rows):
            e_rows = _extract_grouped_rows_from_images(
                db,
                template_headers,
                doc_ids=doc_ids,
                max_rows=None,
            )
            if e_rows:
                if (not filled_rows) or (_rows_score(e_rows) >= _rows_score(filled_rows)):
                    filled_rows = e_rows
                    logger.info("Strategy E (grouped image extraction): %s rows", len(filled_rows))

        should_try_header_text = (
            (not filled_rows)
            or _rows_are_low_quality(filled_rows)
            or (
                not structured_only_docs
                and not _looks_like_grouped_city_template(template_headers)
            )
        )
        if structured_rows_selected and _rows_are_confidently_structured(filled_rows, template_headers):
            should_try_header_text = False
        if should_try_header_text:
            # Strategy D: header-guided row extraction from narrative text.
            d_rows = _extract_records_from_text_by_headers(
                db,
                template_headers,
                core_fields=core_fields,
                doc_ids=doc_ids,
                max_rows=None,
            )
            if d_rows:
                if (not filled_rows) or (_rows_score(d_rows) >= _rows_score(filled_rows)):
                    filled_rows = d_rows
                    logger.info("Strategy D (header-guided text extraction): %s rows", len(filled_rows))

        rows_requested = len(filled_rows)
        truncated = False
        if max_rows is not None and rows_requested > max_rows:
            filled_rows = filled_rows[:max_rows]
            truncated = True

        # Final LLM gap fill for eligible textual documents
        try:
            gap_cols = []
            for ci, col_name in enumerate(template_headers):
                if _is_identifier_like_header(col_name):
                    continue
                col_values = [
                    _clean_value((row.get("cells", {}) or {}).get(str(ci), ""))
                    for row in filled_rows
                ]
                if any(not value for value in col_values):
                    gap_cols.append((ci, col_name))

            gap_assessment = _assess_horizontal_gap_fill_strategy(
                db,
                filled_rows,
                template_headers,
                gap_cols,
                doc_ids,
            )
            if gap_assessment.get("reason") == "schema_alignment_failed":
                diagnostics.append(
                    {
                        "code": "schema_alignment_failed",
                        "message": "缁撴瀯鏄犲皠澶辫触锛岄渶瑕佹洿寮?schema 瀵归綈",
                        "gap_column_count": int(gap_assessment.get("gap_column_count", 0) or 0),
                        "structural_gap_count": int(gap_assessment.get("structural_gap_count", 0) or 0),
                        "gap_ratio": float(gap_assessment.get("gap_ratio", 0.0) or 0.0),
                    }
                )

            filled_rows = _llm_fill_gaps_horizontal(db, filled_rows, template_headers, doc_ids)

            # Fix 7: Post-process horizontal rows — clean indicator names with embedded numbers
            filled_rows = _postprocess_horizontal_indicator_names(filled_rows, template_headers)

            # Fix 8: Batch LLM extraction for large horizontal templates with many empty rows.
            # Uses template row labels from sheet['rows'] to discover missing indicators,
            # then batch-queries the LLM to fill their values from the source text.
            _template_rows = sheet.get("rows", []) or []
            _template_row_count = max(0, len(_template_rows) - 1)  # Exclude header row
            _fix8_should_run = (
                _template_row_count > len(filled_rows) + 20
                and len(filled_rows) < _template_row_count * 0.8
            )
            if _fix8_should_run:
                try:
                    _fix8_text = _collect_source_text(db, doc_ids)
                    if _fix8_text and len(_fix8_text) >= 200:
                        from services.llm_service import llm_service as _fix8_llm
                        _ind_col = None
                        _val_cols = []
                        for ci, h in enumerate(template_headers):
                            hl = str(h or '').lower()
                            if any(kw in hl for kw in ('指标', '名称', '项目')) and _ind_col is None:
                                _ind_col = ci
                            elif h and h.strip():
                                if any(kw in hl for kw in ('单位', '计量', '备注', '说明')):
                                    continue
                                _val_cols.append((ci, h))
                        if _ind_col is not None and _val_cols:
                            _existing_inds = set()
                            for row in filled_rows:
                                cells = row.get('cells', {}) or {}
                                ind = str(cells.get(str(_ind_col), '') or '').strip()
                                if ind:
                                    _existing_inds.add(ind)
                            _missing_inds = []
                            for tr in _template_rows[1:]:
                                if isinstance(tr, list) and _ind_col < len(tr):
                                    ind = str(tr[_ind_col] or '').strip()
                                elif isinstance(tr, dict):
                                    cells = tr.get('cells', tr)
                                    ind = str(cells.get(str(_ind_col), '') or '').strip()
                                else:
                                    continue
                                if ind and len(ind) >= 2 and ind not in _existing_inds:
                                    _missing_inds.append(ind)
                                    _existing_inds.add(ind)
                            if _missing_inds:
                                logger.info("Fix 8: %d template indicators missing, batch LLM extraction", len(_missing_inds))
                                _B8 = 30
                                _MB8 = 17  # Cover up to 510 indicators (enough for 公报's 504)
                                _batch_filled = 0

                                # Build all batches upfront
                                _all_batches = []
                                for bi in range(0, len(_missing_inds), _B8):
                                    if bi // _B8 >= _MB8:
                                        break
                                    batch = _missing_inds[bi:bi + _B8]
                                    fnames = []
                                    for ind in batch:
                                        for ci, h in _val_cols:
                                            fnames.append(ind + '的' + h)
                                    _all_batches.append((batch, fnames))

                                # Execute batches in parallel
                                from concurrent.futures import ThreadPoolExecutor, as_completed
                                def _fix8_extract_batch(fnames_list):
                                    return _fix8_llm.extract_targeted_key_info(
                                        fnames_list, _fix8_text, filename='', timeout_seconds=10.0,
                                    )

                                _all_results = []
                                with ThreadPoolExecutor(max_workers=4) as _fix8_pool:
                                    _futures = {
                                        _fix8_pool.submit(_fix8_extract_batch, fnames): (idx, batch)
                                        for idx, (batch, fnames) in enumerate(_all_batches)
                                    }
                                    for future in as_completed(_futures):
                                        idx, batch = _futures[future]
                                        try:
                                            items = future.result()
                                            _all_results.append((batch, items or []))
                                        except Exception as be:
                                            logger.debug('Fix 8 batch %d failed: %s', idx, be)

                                # Merge results into filled_rows (sequential, thread-safe)
                                for batch, items in _all_results:
                                    for item in items:
                                        fn = str(item.get('field_name', '') or '').strip()
                                        fv = _clean_value(item.get('field_value', ''))
                                        if not fn or not fv:
                                            continue
                                        for ind in batch:
                                            matched = False
                                            for ci, h in _val_cols:
                                                key = ind + '的' + h
                                                if fn == key:
                                                    existing_ri = None
                                                    for eri, er in enumerate(filled_rows):
                                                        if str((er.get('cells', {}) or {}).get(str(_ind_col), '') or '').strip() == ind:
                                                            existing_ri = eri
                                                            break
                                                    if existing_ri is not None:
                                                        filled_rows[existing_ri].setdefault('cells', {})[str(ci)] = fv
                                                    elif len(filled_rows) < _template_row_count:
                                                        filled_rows.append({"row_index": len(filled_rows), "cells": {str(_ind_col): ind, str(ci): fv}})
                                                    _batch_filled += 1
                                                    matched = True
                                                    break
                                            if matched:
                                                break
                                if _batch_filled:
                                    logger.info('Fix 8: Batch LLM filled %d cells from %d missing indicators (%d parallel batches)', _batch_filled, len(_missing_inds), len(_all_batches))
                except Exception as fix8_exc:
                    logger.debug('Fix 8 failed: %s', fix8_exc)

            verification_summary = _llm_verify_high_risk_horizontal_cells(
                db,
                filled_rows,
                template_headers,
                doc_ids=doc_ids,
            )
            if verification_summary.get("checked", 0):
                diagnostics.append(
                    {
                        "code": "high_risk_fields_verified",
                        "message": "已对日期、金额、百分比、人数和指标值执行轻量复核",
                        "checked": int(verification_summary.get("checked", 0) or 0),
                        "updated": int(verification_summary.get("updated", 0) or 0),
                    }
                )
        except Exception as e:
            logger.error(f"LLM horizontal gap fill failed: {e}")

        if max_rows is not None and len(filled_rows) > max_rows:
            filled_rows = filled_rows[:max_rows]

        for i, row in enumerate(filled_rows):
            row["row_index"] = i

        diagnostics.extend(
            _validate_section_level_alignment(
                sheet,
                {
                    "filled_rows": filled_rows,
                },
            )
        )

        text_quality = _assess_text_fill_quality(filled_rows, template_headers, core_fields=core_fields)
        extracted_item_count = _count_extracted_items_for_docs(db, doc_ids) if _docs_are_text_friendly_only(db, doc_ids) else 0
        if _docs_are_text_friendly_only(db, doc_ids) and (
            not filled_rows
            or _rows_are_low_quality(filled_rows)
            or text_quality.get("core_coverage_ratio", 0.0) < 0.45
            or text_quality.get("dense_row_ratio", 0.0) < 0.5
            or text_quality.get("fragment_row_ratio", 0.0) > 0.5
            or text_quality.get("record_consistency_ratio", 0.0) < 0.55
            or text_quality.get("title_fragment_ratio", 0.0) > 0.2
            or (extracted_item_count == 0 and text_quality.get("core_coverage_ratio", 0.0) < 0.7)
        ):
            diagnostics.append(
                {
                    "code": "low_coverage_generated",
                    "message": "模板字段覆盖不足，未生成结果",
                    "blocking": True,
                    "filled_row_count": len(filled_rows),
                    "gap_ratio": 1.0 if not filled_rows else 0.0,
                    "extracted_item_count": extracted_item_count,
                    **text_quality,
                }
            )
        elif (
            structured_only_docs
            and structured_match_fillable_columns >= _min_required_mapped_columns(template_headers)
            and structured_expected_rows > 0
        ):
            effective_row_count = rows_requested if rows_requested else len(filled_rows)
            low_coverage_ratio = effective_row_count / max(structured_expected_rows, 1)
            if effective_row_count == 0 or (
                structured_expected_rows >= 20 and low_coverage_ratio < 0.05
            ):
                diagnostics.append(
                    {
                        "code": "structured_low_coverage_generated",
                        "message": "结构化数据已匹配到模板，但生成结果过少，未输出结果",
                        "blocking": True,
                        "filled_row_count": len(filled_rows),
                        "rows_requested": rows_requested,
                        "expected_rows": structured_expected_rows,
                        "matched_columns": structured_match_fillable_columns,
                        "coverage_ratio": round(low_coverage_ratio, 4),
                    }
                )

        result = {"filled_rows": filled_rows, "orientation": "horizontal", "max_rows": max_rows}
        if diagnostics:
            deduped_diagnostics: List[Dict[str, Any]] = []
            seen_diag_keys = set()
            for diagnostic in diagnostics:
                key = (
                    diagnostic.get("code"),
                    diagnostic.get("message"),
                    diagnostic.get("gap_ratio"),
                    diagnostic.get("matched_columns"),
                )
                if key in seen_diag_keys:
                    continue
                seen_diag_keys.add(key)
                deduped_diagnostics.append(diagnostic)
            result["diagnostics"] = deduped_diagnostics
        if truncated:
            result.update(
                {
                    "truncated": True,
                    "row_limit": max_rows,
                    "rows_requested": rows_requested,
                    "rows_written": len(filled_rows),
                }
            )
        return result

    def _fill_vertical(self, db: Session, sheet: Dict, source_tables: List[Dict], doc_ids: list) -> Dict:
        """Fill a vertical template where field names are in the first column."""
        headers_info = sheet.get("headers", [])
        all_template_fields = [h["name"] for h in headers_info]
        field_rows = {h["name"]: h.get("row", i) for i, h in enumerate(headers_info)}
        fill_targets = _get_sheet_fill_targets(sheet)
        template_fields = fill_targets.get("core_fields") or all_template_fields

        filled_cells = []
        diagnostics: List[Dict[str, Any]] = []

        # 缁涙牜鏆怉: 濠ф劘銆冮弽?
        if source_tables:
            for src in source_tables:
                if not src["rows"]:
                    continue
                first_row = src["rows"][0]
                candidate_pairs: List[Tuple[float, str, int, str]] = []
                for tf in template_fields:
                    for si, sh in enumerate(src["headers"]):
                        source_value = first_row[si] if si < len(first_row) else ""
                        cleaned_value = _clean_value(source_value)
                        score = _semantic_template_field_score(tf, sh, source_value)
                        if score >= 0.55 and cleaned_value and value_compatible_with_field(tf, cleaned_value):
                            candidate_pairs.append((score, tf, si, cleaned_value))
                used_fields = set()
                used_source_indices = set()
                for score, tf, si, cleaned_value in sorted(candidate_pairs, key=lambda item: item[0], reverse=True):
                    if tf in used_fields or si in used_source_indices:
                        continue
                    ri = field_rows.get(tf, -1)
                    if ri >= 0:
                        filled_cells.append({"row": ri, "col": 1, "value": cleaned_value, "field_name": tf})
                        used_fields.add(tf)
                        used_source_indices.add(si)

        # 缁涙牜鏆怋: 閺傚洦婀扮憴锝嗙€?
        if not filled_cells:
            records = _get_records_from_text(db, template_fields, doc_ids)
            if records and len(records) > 0:
                # 閸欐牜顑囨稉鈧弶陇顔囪ぐ鏇烇綖閸忋儳鐝悧?
                first = records[0].get("cells", {})
                for ci_str, val in first.items():
                    ci = int(ci_str)
                    if ci < len(template_fields):
                        tf = template_fields[ci]
                        ri = field_rows.get(tf, -1)
                        if ri >= 0:
                            cleaned = _clean_value(val)
                            if cleaned:
                                filled_cells.append({"row": ri, "col": 1, "value": cleaned, "field_name": tf})

        # Strategy C: ExtractedData — complementary merge (always runs for unfilled fields)
        filled_field_names_bc = {c.get("field_name") for c in filled_cells if _clean_value(c.get("value", ""))}
        unfilled_fields_c = [tf for tf in template_fields if tf not in filled_field_names_bc]
        if unfilled_fields_c:
            if doc_ids:
                all_ed = db.query(ExtractedData).filter(ExtractedData.document_id.in_(doc_ids)).all()
            else:
                all_ed = (
                    db.query(ExtractedData)
                    .join(Document, ExtractedData.document_id == Document.id)
                    .filter(Document.is_current == True)  # noqa: E712
                    .all()
                )

            # Fix 5+6: Relaxed matching — high-score bypasses type check;
            #          field_name dedup instead of ed_index dedup to prevent starvation
            candidate_pairs: List[Tuple[float, str, int, str, str]] = []
            for tf in unfilled_fields_c:
                for ed_index, ed in enumerate(all_ed):
                    best_val = _clean_value(ed.field_value)
                    score = _semantic_template_field_score(tf, ed.field_name, ed.field_value)
                    # Fix 5: score >= 0.70 bypasses value_compatible check
                    if score >= 0.55 and best_val:
                        if score >= 0.70 or value_compatible_with_field(tf, best_val):
                            candidate_pairs.append((score, tf, ed_index, best_val, ed.field_name))
            used_fields = set(filled_field_names_bc)
            # Fix 6: Track (field_name, value) pairs instead of ed_index to allow
            #        multiple template fields to match different aspects of similar data
            used_field_value_pairs: set = set()
            for score, tf, ed_index, best_val, ed_name in sorted(candidate_pairs, key=lambda item: item[0], reverse=True):
                if tf in used_fields:
                    continue
                # Fix 6: Allow same ed to fill multiple fields, but prevent exact same
                # (ed_field_name, value) from filling more than 3 template fields
                fv_key = (ed_name, best_val)
                fv_count = sum(1 for k in used_field_value_pairs if k == fv_key)
                if fv_count >= 3:
                    continue
                ri = field_rows.get(tf, -1)
                if ri >= 0:
                    filled_cells.append({"row": ri, "col": 1, "value": best_val, "field_name": tf})
                    used_fields.add(tf)
                    used_field_value_pairs.add(fv_key)

        # 缁涙牜鏆怐: LLM 鐠囶厺绠熼崗婊冪俺 閳?濡偓閺屻儲婀繅顐㈢摟濞堥潧鑻熺悰銉ュ弿
        try:
            filled_cells = _llm_fill_gaps_vertical(db, filled_cells, template_fields, field_rows, doc_ids)

            # Fix 9: Targeted re-extraction for empty fields in vertical templates.
            # After Strategy D, identify still-empty fields and do a focused LLM batch extraction.
            # Only fires for text-heavy documents with significant empty field ratio.
            _fix9_filled_names = set(str(cf.get("field_name", "")).strip() for cf in filled_cells if cf.get("field_name"))
            _fix9_empty = [f for f in all_template_fields if f and f not in _fix9_filled_names and not any(kw in f for kw in ("序号", "编号", "ID"))]
            _fix9_empty_ratio = len(_fix9_empty) / max(len(all_template_fields), 1)
            if _fix9_empty and _fix9_empty_ratio > 0.35 and len(_fix9_empty) <= 30:
                try:
                    _fix9_text = _collect_source_text(db, doc_ids)
                    if _fix9_text and len(_fix9_text) >= 2000:
                        from services.llm_service import llm_service as _fix9_llm
                        # Cap fields to reduce LLM cost per sheet
                        _fix9_batch = _fix9_empty[:15]
                        _fix9_items = _fix9_llm.extract_targeted_key_info(
                            _fix9_batch, _fix9_text, filename='', timeout_seconds=6.0,
                        )
                        _fix9_count = 0
                        for item in (_fix9_items or []):
                            fn = str(item.get('field_name', '') or '').strip()
                            fv = str(item.get('field_value', '') or '').strip()
                            if not fn or not fv:
                                continue
                            # Use field_rows mapping for direct placement
                            ri = field_rows.get(fn, -1)
                            if ri < 0:
                                # Try fuzzy match
                                for tf in _fix9_empty:
                                    if _normalize_header(tf) == _normalize_header(fn):
                                        ri = field_rows.get(tf, -1)
                                        fn = tf
                                        break
                            if ri >= 0 and fn not in _fix9_filled_names:
                                filled_cells.append({"row": ri, "col": 1, "value": fv, "field_name": fn})
                                _fix9_filled_names.add(fn)
                                _fix9_count += 1
                        if _fix9_count:
                            logger.info("Fix 9: Vertical re-extraction filled %d of %d empty fields", _fix9_count, len(_fix9_empty))
                except Exception as fix9_exc:
                    logger.debug("Fix 9 failed: %s", fix9_exc)

            verification_summary = _llm_verify_high_risk_vertical_cells(
                db,
                filled_cells,
                template_fields,
                doc_ids=doc_ids,
            )
            if verification_summary.get("checked", 0):
                diagnostics.append(
                    {
                        "code": "high_risk_fields_verified",
                        "message": "已对日期、金额、百分比、人数和指标值执行轻量复核",
                        "checked": int(verification_summary.get("checked", 0) or 0),
                        "updated": int(verification_summary.get("updated", 0) or 0),
                    }
                )
        except Exception as e:
            logger.error(f"LLM vertical gap fill/verification failed: {e}")

        coverage_summary = _build_vertical_coverage_summary(template_fields, filled_cells)
        if (
            int(coverage_summary.get("template_field_count", 0) or 0) >= _VERTICAL_LOW_COVERAGE_MIN_FIELDS
            and float(coverage_summary.get("coverage_ratio", 0.0) or 0.0) < _VERTICAL_LOW_COVERAGE_THRESHOLD
        ):
            # When all source docs are plain text (TXT/MD), narrative
            # extraction is best-effort; downgrade to warning.
            all_sources_text_only = False
            if doc_ids:
                _src_docs = db.query(Document).filter(Document.id.in_(doc_ids)).all()
                _text_types = {"txt", "md"}
                all_sources_text_only = bool(
                    _src_docs
                    and all(str(d.file_type or "").lower() in _text_types for d in _src_docs)
                )
            should_block = not all_sources_text_only
            diagnostics.append(
                {
                    "code": "low_coverage_generated",
                    "message": "模板字段覆盖不足，未生成结果" if should_block else "模板字段覆盖不足（纯文本源，已保留部分结果）",
                    "blocking": should_block,
                    **coverage_summary,
                }
            )

        logger.info(f"缁旀牜澧楁繅顐㈠晸: {len(filled_cells)} 娑擃亜宕熼崗鍐╃壐")
        result = {
            "filled_cells": filled_cells,
            "orientation": "vertical",
            "coverage_summary": coverage_summary,
        }
        if diagnostics:
            result["diagnostics"] = diagnostics
        return result

    # ============================================================
    # 閸愭瑥鍙嗛弬鍥︽
    # ============================================================

    def _write_xlsx(self, template_path: str, output_path: str, fill_result: Dict):
        wb = openpyxl.load_workbook(template_path)
        for sf in fill_result.get("sheets", []):
            sn = sf.get("sheet_name", "")
            ori = sf.get("orientation", "horizontal")
            ws = None
            if sf.get("is_deferred_source"):
                # Create a new worksheet for deferred source data
                safe_name = str(sn or "补充数据")[:31]  # Excel sheet name limit
                if safe_name in wb.sheetnames:
                    safe_name = f"{safe_name[:27]}_{len(wb.sheetnames)}"
                ws = wb.create_sheet(title=safe_name)
                # Write headers from filled_rows
                filled_rows = sf.get("filled_rows", [])
                if filled_rows:
                    header_cells = filled_rows[0].get("cells", {})
                    # Use template headers from the primary sheet
                    primary_ws = wb[wb.sheetnames[0]]
                    for col_idx in range(1, primary_ws.max_column + 1):
                        header_val = primary_ws.cell(row=1, column=col_idx).value
                        if header_val:
                            ws.cell(row=1, column=col_idx, value=header_val)
                sf["header_row"] = 0  # headers at row 0 (0-indexed)
            elif sn in wb.sheetnames:
                ws = wb[sn]
            elif sn.isdigit() and int(sn) < len(wb.sheetnames):
                ws = wb[wb.sheetnames[int(sn)]]
            else:
                ws = wb[wb.sheetnames[0]]
            if not ws:
                continue

            if ori == "vertical":
                for cf in sf.get("filled_cells", []):
                    ws.cell(row=cf["row"] + 1, column=cf["col"] + 1, value=str(cf["value"]))
            else:
                header_row = sf.get("header_row", None)
                if header_row is None:
                    header_row = 0
                    for row in ws.iter_rows(min_row=1, max_row=10, values_only=False):
                        if any(c.value for c in row):
                            header_row = row[0].row - 1
                            break
                template_data_rows_count = int(sf.get("template_data_rows_count", 0) or 0)
                first_data_row = int(header_row) + 2
                style_source_row = int(header_row) + 1 + template_data_rows_count
                if style_source_row < first_data_row:
                    style_source_row = max(first_data_row, ws.max_row)
                template_max_row = ws.max_row
                style_max_col = max(
                    ws.max_column,
                    max(
                        (
                            int(cs) + 1
                            for rf in sf.get("filled_rows", [])
                            for cs in rf.get("cells", {}).keys()
                        ),
                        default=ws.max_column,
                    ),
                )
                for rf in sf.get("filled_rows", []):
                    ri = rf.get("row_index", 0)
                    ar = int(header_row) + 2 + ri
                    if ar > template_max_row:
                        _clone_openpyxl_row_style(ws, style_source_row, ar, style_max_col)
                    for cs, val in rf.get("cells", {}).items():
                        try:
                            ws.cell(row=ar, column=int(cs) + 1, value=str(val))
                        except AttributeError:
                            pass  # Skip MergedCell

        wb.save(output_path)
        wb.close()

    def _write_docx(self, template_path: str, output_path: str, fill_result: Dict):
        doc = DocxDocument(template_path)
        for sf in fill_result.get("sheets", []):
            sn = sf.get("sheet_name", "0")
            ori = sf.get("orientation", "horizontal")
            max_rows = sf.get("max_rows", None)

            ti = 0
            try:
                ti = int(sn)
            except ValueError:
                pass
            if ti >= len(doc.tables):
                continue

            table = doc.tables[ti]

            if ori == "vertical":
                for cf in sf.get("filled_cells", []):
                    ri, ci = cf["row"], cf["col"]
                    if ri < len(table.rows) and ci < len(table.rows[ri].cells):
                        _set_docx_cell_text_preserving_style(table.rows[ri].cells[ci], str(cf["value"]))
            else:
                filled_rows = sf.get("filled_rows", [])
                style_source_row = table.rows[-1] if table.rows else None
                max_column_index = max(
                    (
                        int(cs)
                        for rf in filled_rows
                        for cs in (rf.get("cells", {}) or {}).keys()
                    ),
                    default=(len(style_source_row.cells) - 1 if style_source_row is not None else -1),
                )
                total_cell_writes = sum(len(rf.get("cells", {}) or {}) for rf in filled_rows)
                bulk_mode = total_cell_writes >= _DOCX_BULK_WRITE_CELL_THRESHOLD

                for rf in filled_rows:
                    row_index = int(rf.get("row_index", 0) or 0)
                    if isinstance(max_rows, int) and max_rows >= 0 and row_index >= max_rows:
                        break

                    ri = row_index + 1
                    current_row_count = len(table._tbl.tr_lst) if bulk_mode else len(table.rows)
                    while ri >= current_row_count:
                        if style_source_row is not None:
                            if bulk_mode:
                                _clone_docx_table_row(table, style_source_row)
                            else:
                                table.add_row()
                                _copy_docx_row_style(style_source_row, table.rows[-1])
                        else:
                            table.add_row()
                        current_row_count += 1

                    if bulk_mode:
                        target_tr = table._tbl.tr_lst[ri]
                        tc_list = list(target_tr.tc_lst)
                        for ci in range(0, max_column_index + 1):
                            if ci < len(tc_list):
                                _set_docx_tc_text_fast(tc_list[ci], "")
                        for cs, val in rf.get("cells", {}).items():
                            ci = int(cs)
                            if ci < len(tc_list):
                                _set_docx_tc_text_fast(tc_list[ci], str(val))
                        continue

                    row = table.rows[ri]
                    for cs, val in rf.get("cells", {}).items():
                        ci = int(cs)
                        if ci < len(row.cells):
                            _set_docx_cell_text_preserving_style(row.cells[ci], str(val))

        doc.save(output_path)



table_fill_service = TableFillService()
