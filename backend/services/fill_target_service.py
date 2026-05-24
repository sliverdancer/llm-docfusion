from __future__ import annotations

import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple


_FIELD_KEY_CLEAN_RE = re.compile(r"[\s:：\-()（）\[\]【】,.，。/\\|_]+")
_GENERIC_FIELD_KEYS = {
    "序号",
    "编号",
    "项目",
    "指标",
    "类别",
    "字段",
    "内容",
    "名称",
    "单位",
    "备注",
    "说明",
    "注",
    "来源",
}
_OPTIONAL_FIELD_HINTS = ("备注", "说明", "附注", "注：", "注", "单位", "来源")
_SECTION_FIELD_HINTS = ("基本情况", "总体情况", "主要情况", "有关情况", "情况说明", "说明")
_SECTION_REQUIRED_HINTS = ("主要", "核心", "基本", "总体", "主要情况", "主要指标", "核心指标")

_FIELD_ALIAS_LEXICON = {
    "GDP": ["GDP", "gdp", "地区生产总值", "国内生产总值", "生产总值"],
    "地区生产总值": ["地区生产总值", "国内生产总值", "生产总值", "GDP", "gdp"],
    "一般公共预算收入": ["一般公共预算收入", "公共预算收入", "财政收入", "预算收入"],
    "一般公共预算支出": ["一般公共预算支出", "公共预算支出", "财政支出", "预算支出"],
    "社会消费品零售总额": ["社会消费品零售总额", "消费品零售总额", "社会零售总额", "社零总额", "零售总额"],
    "常住人口": ["常住人口", "年末常住人口", "人口"],
    "常住人口城镇化率": ["常住人口城镇化率", "人口城镇化率", "城镇化率"],
    "优良天数": ["优良天数", "空气质量优良天数"],
    "优良率": ["优良率", "空气质量优良率", "空气质量达标率", "达标率"],
    "PM10": ["PM10", "pm10", "可吸入颗粒物", "可吸入颗粒物(PM10)", "可吸入颗粒物（PM10）"],
    "PM2.5": ["PM2.5", "PM25", "pm2.5", "pm25", "细颗粒物", "细颗粒物(PM2.5)", "细颗粒物（PM2.5）"],
    "AQI": ["AQI", "aqi", "空气质量指数"],
    "O3": ["O3", "o3", "臭氧", "臭氧(O3)", "臭氧（O3）"],
    "SO2": ["SO2", "so2", "二氧化硫", "二氧化硫(SO2)", "二氧化硫（SO2）"],
    "NO2": ["NO2", "no2", "二氧化氮", "二氧化氮(NO2)", "二氧化氮（NO2）"],
    "病例数": ["病例数", "确诊病例", "新增病例", "感染者", "确诊人数"],
}

_PUBLIC_HEALTH_FIELD_FAMILIES = {
    "country": ["country", "countryregion", "country_region", "country/region", "国家", "国家地区", "国家/地区"],
    "province": ["province", "state", "province_state", "state_province", "省份", "省", "州", "省州"],
    "city": ["city", "cityname", "城市", "城市名", "地区", "区域"],
    "date": ["date", "reportdate", "update_date", "observationdate", "日期", "报告日期", "更新时间", "统计日期"],
    "confirmed_total": ["confirmed", "totalcases", "cumulativecases", "confirmedtotal", "cumcases", "cum_cases", "cumconfirmed", "cum_confirmed", "累计确诊", "累计确诊病例", "确诊总数", "累计病例"],
    "confirmed_new": ["newcases", "newconfirmed", "dailycases", "daily_confirmed", "新增确诊", "新增病例", "新增确诊病例", "当日新增"],
    "deaths_total": ["deaths", "totaldeaths", "cumulativedeaths", "deathstotal", "fatalities", "fatality_total", "累计死亡", "死亡总数", "死亡人数", "累计死亡病例"],
    "deaths_new": ["newdeaths", "dailydeaths", "new_fatalities", "新增死亡", "新增死亡病例", "当日死亡"],
    "recovered_total": ["recovered", "totalrecovered", "累计治愈", "治愈总数", "累计康复", "康复总数", "治愈人数", "康复人数"],
    "active_cases": ["active", "activecases", "currentcases", "in_treatment", "undertreatment", "under_treatment", "hospitalized_now", "现存病例", "现存确诊", "现有病例", "在院病例"],
    "tests_total": ["tests", "totaltests", "testsperformed", "test_count", "累计检测", "检测总数", "核酸检测总量", "总检测量"],
    "positivity_rate": ["positivity", "positivityrate", "positive_rate", "阳性率", "核酸阳性率", "检测阳性率"],
}

_FIELD_AMOUNT_HINTS = ("金额", "价格", "费用", "收入", "支出", "预算", "工资", "总值", "GDP", "零售总额", "投资")
_FIELD_PERCENT_HINTS = ("比例", "占比", "百分比", "增长率", "优良率", "城镇化率", "达标率", "率")
_FIELD_COUNT_HINTS = ("数量", "总量", "总数", "人数", "人口", "病例", "天数", "户数", "家数", "企业数", "万家")
_FIELD_AIR_HINTS = ("PM10", "PM2.5", "AQI", "O3", "SO2", "NO2", "浓度", "优良天数", "优良率")
_SECTION_DATETIME_PATTERNS = [
    re.compile(r"(\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}:\d{2}(?:\.\d+)?)"),
    re.compile(r"(\d{4}/\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}:\d{2}(?:\.\d+)?)"),
    re.compile(r"(\d{4}年\d{1,2}月\d{1,2}日\d{1,2}时\d{1,2}分?)"),
]
_SECTION_ENTITY_LABELS = {
    "country": ("国家/地区", "国家地区", "国家", "country", "country/region", "region"),
    "province": ("省份", "省级", "省", "州", "province", "state"),
    "city": ("城市", "city"),
    "site": ("站点", "监测点", "site", "station"),
    "product": ("商品", "product", "sku"),
    "person": ("用户", "人员", "person", "user"),
}
_SECTION_ENTITY_FALLBACK_PATTERNS = {
    "country": re.compile(r"([\u4e00-\u9fa5A-Za-z·\-/()]+(?:国|地区))"),
    "province": re.compile(r"([\u4e00-\u9fa5A-Za-z·\-/()]+(?:省|自治区|州))"),
    "city": re.compile(r"([\u4e00-\u9fa5A-Za-z·\-/()]+(?:市|盟|地区))"),
    "site": re.compile(r"([\u4e00-\u9fa5A-Za-z0-9·\-/()]+(?:站|监测点|站点))"),
}


_SECTION_DATETIME_PATTERNS.extend(
    [
        re.compile(r"(\d{4}年\d{1,2}月\d{1,2}日\d{1,2}时\d{1,2}分)"),
    ]
)
_SECTION_ENTITY_LABELS.update(
    {
        "country_cn": ("国家/地区", "国家地区", "国家"),
        "province_cn": ("省份", "省级", "省", "州"),
        "city_cn": ("城市",),
        "site_cn": ("站点", "监测点"),
        "product_cn": ("商品",),
        "person_cn": ("用户", "人员"),
    }
)
_SECTION_ENTITY_FALLBACK_PATTERNS.update(
    {
        "country_cn": re.compile(r"([\u4e00-\u9fa5A-Za-z\-/()]+(?:国|国家|地区))"),
        "province_cn": re.compile(r"([\u4e00-\u9fa5A-Za-z\-/()]+(?:省|自治区|州))"),
        "city_cn": re.compile(r"([\u4e00-\u9fa5A-Za-z\-/()]+(?:市|盟|地区))"),
        "site_cn": re.compile(r"([\u4e00-\u9fa5A-Za-z0-9\-/()]+(?:站|监测点|站点))"),
    }
)
_SECTION_ENTITY_LABELS["country"] = tuple(list(_SECTION_ENTITY_LABELS.get("country", ())) + ["国家/地区", "国家地区", "国家"])
_SECTION_ENTITY_LABELS["province"] = tuple(list(_SECTION_ENTITY_LABELS.get("province", ())) + ["省份", "省级", "省", "州"])
_SECTION_ENTITY_LABELS["city"] = tuple(list(_SECTION_ENTITY_LABELS.get("city", ())) + ["城市"])
_SECTION_ENTITY_LABELS["site"] = tuple(list(_SECTION_ENTITY_LABELS.get("site", ())) + ["站点", "监测点"])
_SECTION_ENTITY_FALLBACK_PATTERNS["country"] = re.compile(r"([\u4e00-\u9fa5A-Za-z\-/()]+(?:国|国家|地区))")
_SECTION_ENTITY_FALLBACK_PATTERNS["province"] = re.compile(r"([\u4e00-\u9fa5A-Za-z\-/()]+(?:省|自治区|州))")
_SECTION_ENTITY_FALLBACK_PATTERNS["city"] = re.compile(r"([\u4e00-\u9fa5A-Za-z\-/()]+(?:市|盟|地区))")
_SECTION_ENTITY_FALLBACK_PATTERNS["site"] = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9\-/()]+(?:站|监测点|站点))")


@lru_cache(maxsize=2048)
def normalize_field_key(text: str) -> str:
    return _FIELD_KEY_CLEAN_RE.sub("", str(text or "").strip()).lower()


def clean_candidate_value(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "").strip(" ,，。；;：:"))


@lru_cache(maxsize=1024)
def resolve_canonical_field_families(field_name: str) -> tuple:
    normalized_name = normalize_field_key(field_name)
    if not normalized_name:
        return ()

    matches: List[str] = []
    for family, values in _PUBLIC_HEALTH_FIELD_FAMILIES.items():
        family_key = normalize_field_key(family)
        normalized_values = [normalize_field_key(value) for value in values]
        if normalized_name == family_key:
            matches.append(family)
            continue
        if any(value and (normalized_name == value or normalized_name in value or value in normalized_name) for value in normalized_values):
            matches.append(family)

    seen = set()
    ordered: List[str] = []
    for family in matches:
        if family in seen:
            continue
        seen.add(family)
        ordered.append(family)
    return tuple(ordered)


@lru_cache(maxsize=1024)
def infer_field_value_kind(field_name: str) -> str:
    name = str(field_name or "")
    normalized_name = normalize_field_key(name)
    if not normalized_name:
        return "generic"

    canonical_families = resolve_canonical_field_families(name)
    if any(token.lower() in normalized_name for token in ("pm10", "pm25", "aqi", "o3", "so2", "no2")):
        return "air_metric"
    if "date" in canonical_families or any(token in name for token in ("日期", "时间", "年份", "月份")):
        return "date"
    if "positivity_rate" in canonical_families:
        return "percentage"
    if any(family in canonical_families for family in ("confirmed_total", "confirmed_new", "deaths_total", "deaths_new", "recovered_total", "active_cases", "tests_total")):
        return "count"
    if any(token.lower() in name.lower() for token in _FIELD_PERCENT_HINTS):
        return "percentage"
    if any(token.lower() in name.lower() for token in _FIELD_AMOUNT_HINTS):
        return "amount"
    if any(token.lower() in name.lower() for token in _FIELD_COUNT_HINTS):
        return "count"
    if any(token.lower() in name.lower() for token in _FIELD_AIR_HINTS):
        return "air_metric"
    if any(family in canonical_families for family in ("country", "province", "city")):
        return "location"
    return "generic"


@lru_cache(maxsize=1024)
def build_field_alias_candidates(field_name: str) -> tuple:
    original_name = str(field_name or "").strip()
    normalized_name = normalize_field_key(original_name)
    if not normalized_name:
        return []

    aliases = {original_name}
    for anchor, values in _FIELD_ALIAS_LEXICON.items():
        normalized_anchor = normalize_field_key(anchor)
        normalized_values = [normalize_field_key(value) for value in values]
        if (
            normalized_anchor in normalized_name
            or normalized_name in normalized_anchor
            or any(value and (value in normalized_name or normalized_name in value) for value in normalized_values)
        ):
            aliases.update(values)

    for values in _PUBLIC_HEALTH_FIELD_FAMILIES.values():
        normalized_values = [normalize_field_key(value) for value in values]
        if any(value and (value in normalized_name or normalized_name in value) for value in normalized_values):
            aliases.update(values)

    if "gdp" in normalized_name or "生产总值" in original_name:
        aliases.update(["GDP", "gdp", "地区生产总值", "国内生产总值", "生产总值"])
    if "预算收入" in original_name or "财政收入" in original_name:
        aliases.update(["一般公共预算收入", "公共预算收入", "财政收入", "预算收入"])
    if "零售总额" in original_name:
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
        alias_key = normalize_field_key(alias_text)
        if not alias_text or not alias_key or alias_key in seen:
            continue
        seen.add(alias_key)
        cleaned_aliases.append(alias_text)
    cleaned_aliases.sort(key=lambda value: len(normalize_field_key(value)), reverse=True)
    return tuple(cleaned_aliases)


@lru_cache(maxsize=512)
def infer_value_unit_kind(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return "unknown"
    if re.search(r"\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?", text):
        return "date"
    if re.search(r"(?:%|个百分点)$", text):
        return "percentage"
    if re.search(r"(?:万亿元|亿元|万元|元)$", text):
        return "amount"
    if re.search(r"(?:万人|人|天|例|家|户|个|万家)$", text):
        return "count"
    if re.search(r"(?:微克/立方米|AQI)$", text, re.IGNORECASE):
        return "air_metric"
    return "generic"


def value_compatible_with_field(field_name: str, value: str) -> bool:
    expected_kind = infer_field_value_kind(field_name)
    actual_kind = infer_value_unit_kind(value)
    if not str(value or "").strip():
        return False
    if expected_kind in {"generic", "location"}:
        return True
    if actual_kind == expected_kind:
        return True
    if expected_kind in {"count", "amount"} and actual_kind == "generic" and re.search(r"^[+-]?\d[\d,]*(?:\.\d+)?$", str(value or "").strip()):
        return True
    # Fix 5b: Handle mixed values — if the value CONTAINS the expected unit type, accept it
    text = str(value or "").strip()
    if expected_kind == "percentage" and re.search(r"(?:%|百分点|个百分点)", text):
        return True
    if expected_kind == "amount" and re.search(r"(?:万亿元|亿元|万元|元|亿)", text):
        return True
    if expected_kind == "count" and re.search(r"(?:万人|人|天|例|家|户|个|万家)", text):
        return True
    return False


def _parse_section_datetime(text: str) -> Optional[datetime]:
    raw = str(text or "").strip()
    if not raw:
        return None
    normalized_cn = (
        raw.replace("年", "-")
        .replace("月", "-")
        .replace("日", " ")
        .replace("时刻", "")
        .replace("时", ":")
        .replace("分", "")
        .replace("/", "-")
    )
    normalized_cn = re.sub(r"\s+", " ", normalized_cn).strip(" :-")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(normalized_cn, fmt)
        except ValueError:
            continue
    normalized = (
        raw.replace("年", "-")
        .replace("月", "-")
        .replace("日", " ")
        .replace("时", ":")
        .replace("分", "")
        .replace("/", "-")
    )
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(normalized, fmt)
        except ValueError:
            continue
    return None


def _extract_local_date_range(text: str) -> Optional[Dict[str, str]]:
    source = str(text or "").strip()
    if not source:
        return None
    explicit_matches = re.findall(r"\d{4}[/-]\d{1,2}[/-]\d{1,2}\s+\d{1,2}:\d{2}:\d{2}(?:\.\d+)?|\d{4}年\d{1,2}月\d{1,2}日\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:时刻)?", source)
    for match_text in explicit_matches:
        dt = _parse_section_datetime(match_text)
        if not dt:
            continue
        start = dt.strftime("%Y-%m-%d %H:%M:%S")
        return {"start": start, "end": start}
    for pattern in _SECTION_DATETIME_PATTERNS:
        match = pattern.search(source)
        if not match:
            continue
        dt = _parse_section_datetime(match.group(1))
        if not dt:
            continue
        start = dt.strftime("%Y-%m-%d %H:%M:%S")
        end = (dt + timedelta(seconds=0)).strftime("%Y-%m-%d %H:%M:%S")
        return {"start": start, "end": end}
    return None


def _extract_local_entity_scope(text: str, headers: List[str]) -> Dict[str, Any]:
    source = str(text or "").strip()
    normalized = source.lower()
    level = ""
    include: List[str] = []

    direct_patterns = [
        ("city", re.compile(r"([\u4e00-\u9fa5]{2,3}市)(?=各(?:监测站点|站点|区域|行政区|区县))")),
        ("province", re.compile(r"([\u4e00-\u9fa5]{2,8}(?:省|自治区|州))(?=各)")),
        ("country", re.compile(r"([\u4e00-\u9fa5A-Za-z]{2,20}(?:国家/地区|国家地区|国家|地区))(?=各)")),
        ("site", re.compile(r"([\u4e00-\u9fa5A-Za-z0-9\-]{2,40}(?:站|监测点|站点))")),
    ]
    for candidate_level, pattern in direct_patterns:
        direct_matches = [str(item or "").strip() for item in pattern.findall(source) if str(item or "").strip()]
        if direct_matches:
            level = candidate_level
            include.extend(direct_matches)
            break

    if not include:
        for candidate, labels in _SECTION_ENTITY_LABELS.items():
            canonical_candidate = str(candidate or "").replace("_cn", "")
            if any(label.lower() in normalized for label in labels):
                level = canonical_candidate
                for label in labels:
                    pattern = re.compile(rf"{re.escape(label)}\s*[：:]\s*([^\s，。,；;（）()]+)")
                    match = pattern.search(source)
                    if match:
                        include.append(str(match.group(1)).strip())
                        break
            if include:
                break

    if not include:
        normalized_headers = [normalize_field_key(header) for header in headers or []]
        raw_headers = [str(header or "") for header in headers or []]
        header_based_level = ""
        if any("city" in header for header in normalized_headers) or any("城市" in header for header in raw_headers):
            header_based_level = "city"
        elif any("country" in header for header in normalized_headers) or any("国家" in header for header in raw_headers):
            header_based_level = "country"
        elif any("province" in header for header in normalized_headers) or any("省" in header for header in raw_headers):
            header_based_level = "province"
        elif any("station" in header for header in normalized_headers) or any(("站点" in header) or ("监测点" in header) for header in raw_headers):
            header_based_level = "site"
        if any("城市" in header for header in headers or []) or any("city" in header for header in normalized_headers):
            header_based_level = "city"
        elif any("国家" in header for header in headers or []) or any("country" in header for header in normalized_headers):
            header_based_level = "country"
        elif any("省" in header for header in headers or []) or any("province" in header for header in normalized_headers):
            header_based_level = "province"
        elif any("站点" in header for header in headers or []) or any("station" in header for header in normalized_headers):
            header_based_level = "site"
        if header_based_level:
            fallback_pattern = _SECTION_ENTITY_FALLBACK_PATTERNS.get(header_based_level)
            if fallback_pattern:
                match = fallback_pattern.search(source)
                if match:
                    level = header_based_level
                    include.append(str(match.group(1)).strip())

    deduped: List[str] = []
    seen = set()
    for item in include:
        value = _normalize_section_entity_value(level, item)
        if not value or value in seen:
            continue
        seen.add(value)
        deduped.append(value)

    return {
        "level": level,
        "include": deduped,
        "exclude": [],
    }


def _normalize_section_entity_value(level: str, value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(
        r"^(?:表[一二三四五六七八九十0-9]+|填写|关于|请将|请填|其中|监测时间为|监测时间|时间为|时间|城市|国家/地区|国家地区|国家|省份|省|地区|站点|监测点)+",
        "",
        text,
    ).strip(" ：:，,。；;")
    patterns = {
        "country": re.compile(r"([\u4e00-\u9fa5A-Za-z]{1,30}(?:国家/地区|国家地区|国家|地区))"),
        "province": re.compile(r"([\u4e00-\u9fa5A-Za-z]{1,30}(?:省|自治区|州))"),
        "city": re.compile(r"([\u4e00-\u9fa5A-Za-z]{1,30}(?:市|盟|地区))"),
        "site": re.compile(r"([\u4e00-\u9fa5A-Za-z0-9\-]{1,40}(?:站|监测点|站点))"),
    }
    pattern = patterns.get(str(level or "").strip())
    if not pattern:
        return text
    if str(level or "").strip() == "city":
        city_matches = re.findall(r"(?:[\u4e00-\u9fa5]{2,3}市|[\u4e00-\u9fa5]{2,6}(?:盟|地区))", text)
        if city_matches:
            return city_matches[-1]
    if str(level or "").strip() == "province":
        province_matches = re.findall(r"(?:[\u4e00-\u9fa5]{2,6}省|[\u4e00-\u9fa5]{2,10}自治区|[\u4e00-\u9fa5]{2,6}州)", text)
        if province_matches:
            return province_matches[-1]
    matches = pattern.findall(text)
    if matches:
        return str(matches[-1]).strip()
    return text


def build_section_context_model(
    context_text: str,
    headers: Optional[List[str]] = None,
    *,
    orientation: str = "horizontal",
) -> Dict[str, Any]:
    header_names = [str(header or "").strip() for header in headers or [] if str(header or "").strip()]
    date_range = _extract_local_date_range(context_text)
    entity_scope = _extract_local_entity_scope(context_text, header_names)
    active = bool(
        (date_range and date_range.get("start"))
        or (entity_scope.get("level") and (entity_scope.get("include") or entity_scope.get("exclude")))
    )
    return {
        "text": str(context_text or "").strip(),
        "orientation": str(orientation or "horizontal"),
        "local_constraints": {
            "active": active,
            "date_range": date_range,
            "entity_scope": entity_scope,
        },
    }


def semantic_field_match_score(
    target_field: str,
    candidate_field: str,
    candidate_value: str = "",
) -> float:
    target_key = normalize_field_key(target_field)
    candidate_key = normalize_field_key(candidate_field)
    if not target_key or not candidate_key:
        return 0.0

    if target_key == candidate_key:
        score = 1.0
    elif target_key in candidate_key or candidate_key in target_key:
        score = 0.84
    else:
        score = SequenceMatcher(None, target_key, candidate_key).ratio() * 0.65

    target_alias_keys = {normalize_field_key(alias) for alias in build_field_alias_candidates(target_field)}
    candidate_alias_keys = {normalize_field_key(alias) for alias in build_field_alias_candidates(candidate_field)}
    if target_alias_keys and candidate_alias_keys and target_alias_keys.intersection(candidate_alias_keys):
        score = max(score, 0.88)

    target_families = set(resolve_canonical_field_families(target_field))
    candidate_families = set(resolve_canonical_field_families(candidate_field))
    if target_families and candidate_families and target_families.intersection(candidate_families):
        score = max(score, 0.93)

    target_kind = infer_field_value_kind(target_field)
    candidate_kind = infer_field_value_kind(candidate_field)
    value_kind = infer_value_unit_kind(candidate_value)

    if target_kind != "generic" and candidate_kind == target_kind:
        score += 0.08
    if target_kind != "generic" and value_kind == target_kind:
        score += 0.14

    incompatible = {
        ("percentage", "amount"),
        ("percentage", "count"),
        ("amount", "percentage"),
        ("count", "amount"),
        ("count", "percentage"),
        ("air_metric", "amount"),
        ("date", "amount"),
        ("date", "percentage"),
        ("date", "count"),
        ("location", "amount"),
        ("location", "count"),
        ("location", "percentage"),
    }
    if target_kind != "generic" and value_kind != "unknown" and (target_kind, value_kind) in incompatible:
        score -= 0.35
        score = min(score, 0.35)

    if candidate_value and not value_compatible_with_field(target_field, candidate_value):
        score -= 0.25
        score = min(score, 0.45)

    if target_kind == "percentage" and not re.search(r"(?:%|百分点)$", str(candidate_value or "").strip()):
        score -= 0.08
    if target_kind == "amount" and not re.search(r"(?:万亿元|亿元|万元|元)$", str(candidate_value or "").strip()):
        score -= 0.05
    if target_kind == "count" and candidate_value and not re.search(r"(?:万人|人|天|例|家|户|个|万家)$", str(candidate_value or "").strip()):
        score -= 0.05

    return max(0.0, min(1.0, score))


def is_business_fill_field(field_name: str, *, orientation: str = "horizontal") -> Tuple[bool, bool]:
    name = str(field_name or "").strip()
    normalized = normalize_field_key(name)
    if not name or not normalized:
        return False, False

    if any(hint in name for hint in _OPTIONAL_FIELD_HINTS):
        return False, True

    if normalized in {normalize_field_key(value) for value in _GENERIC_FIELD_KEYS}:
        return False, False

    if orientation == "vertical" and any(hint in name for hint in _SECTION_FIELD_HINTS):
        return False, True

    return True, False


def _score_sheet_requirement(
    orientation: str,
    sheet_name: str,
    headers: List[Any],
    core_fields: List[str],
    optional_fields: List[str],
) -> Tuple[float, bool]:
    score = 0.0
    header_names: List[str] = []
    for header in headers:
        if isinstance(header, dict):
            name = str(header.get("name", "") or "").strip()
        else:
            name = str(header or "").strip()
        if name:
            header_names.append(name)

    all_names = [sheet_name, *header_names]
    joined = " ".join(name for name in all_names if name)
    normalized_joined = normalize_field_key(joined)

    if orientation == "horizontal":
        score += 0.55
    else:
        score += 0.35

    if len(core_fields) >= 3:
        score += 0.2
    elif len(core_fields) >= 1:
        score += 0.1

    optional_ratio = len(optional_fields) / max(len(core_fields) + len(optional_fields), 1)
    if optional_ratio >= 0.5:
        score -= 0.15

    if any(hint in joined for hint in _SECTION_REQUIRED_HINTS):
        score += 0.15
    if any(hint in joined for hint in _SECTION_FIELD_HINTS):
        score -= 0.1
    if any(hint in joined for hint in _OPTIONAL_FIELD_HINTS):
        score -= 0.18

    generic_headers = 0
    for name in header_names:
        key = normalize_field_key(name)
        if not key:
            continue
        if key in {normalize_field_key(value) for value in _GENERIC_FIELD_KEYS}:
            generic_headers += 1
    if generic_headers and generic_headers >= max(1, len(header_names) // 2):
        score -= 0.12

    if orientation == "vertical" and len(core_fields) <= 1 and any(hint in normalized_joined for hint in ("备注", "说明", "附注")):
        score -= 0.2

    score = max(0.0, min(1.0, score))
    ambiguous = 0.45 <= score < 0.65
    return score, ambiguous


def _build_sheet_requirement_metadata(
    orientation: str,
    sheet_name: str,
    headers: List[Any],
    core_fields: List[str],
    optional_fields: List[str],
) -> Dict[str, Any]:
    score, ambiguous = _score_sheet_requirement(orientation, sheet_name, headers, core_fields, optional_fields)
    required = score >= 0.55
    return {
        "required": required,
        "required_score": round(score, 4),
        "required_ambiguous": ambiguous,
    }


def build_template_fill_target_model(template_structure: Dict[str, Any]) -> Dict[str, Any]:
    sheets = template_structure.get("sheets", []) or template_structure.get("tables", []) or []
    seen_core = set()
    seen_optional = set()
    sheet_models: List[Dict[str, Any]] = []
    core_fields: List[str] = []
    optional_fields: List[str] = []
    orientations = set()

    for index, sheet in enumerate(sheets):
        orientation = str(sheet.get("orientation", "horizontal") or "horizontal").lower()
        orientations.add(orientation)
        headers = sheet.get("headers", []) or []

        sheet_core: List[str] = []
        sheet_optional: List[str] = []
        local_seen = set()
        for header in headers:
            if isinstance(header, dict):
                name = str(header.get("name", "") or "").strip()
            else:
                name = str(header or "").strip()
            if not name:
                continue
            key = normalize_field_key(name)
            if not key or key in local_seen:
                continue
            local_seen.add(key)

            is_core, is_optional = is_business_fill_field(name, orientation=orientation)
            if is_core:
                sheet_core.append(name)
                if key not in seen_core:
                    seen_core.add(key)
                    core_fields.append(name)
            elif is_optional:
                sheet_optional.append(name)
                if key not in seen_optional and key not in seen_core:
                    seen_optional.add(key)
                    optional_fields.append(name)

        if not sheet_core:
            fallback_headers: List[str] = []
            fallback_seen = set()
            generic_keys = {normalize_field_key(value) for value in _GENERIC_FIELD_KEYS}
            for header in headers:
                if isinstance(header, dict):
                    name = str(header.get("name", "") or "").strip()
                else:
                    name = str(header or "").strip()
                key = normalize_field_key(name)
                if not name or not key or key in fallback_seen:
                    continue
                if key in generic_keys:
                    continue
                fallback_seen.add(key)
                fallback_headers.append(name)
            sheet_core = fallback_headers
            for name in fallback_headers:
                key = normalize_field_key(name)
                if key not in seen_core:
                    seen_core.add(key)
                    core_fields.append(name)

        sheet_name = str(sheet.get("name", "") or sheet.get("sheet_name", "") or "")
        requirement_meta = _build_sheet_requirement_metadata(
            orientation,
            sheet_name,
            headers,
            sheet_core,
            sheet_optional,
        )

        sheet_models.append(
            {
                "index": index,
                "sheet_name": sheet_name,
                "orientation": orientation,
                "core_fields": sheet_core,
                "optional_fields": sheet_optional,
                "section_context": dict(sheet.get("section_context") or {}),
                "local_constraints": dict((sheet.get("section_context") or {}).get("local_constraints") or {}),
                **requirement_meta,
            }
        )

    orientation = "mixed"
    if len(orientations) == 1:
        orientation = next(iter(orientations))

    return {
        "orientation": orientation,
        "core_fields": core_fields,
        "optional_fields": optional_fields,
        "required_section_count": sum(1 for item in sheet_models if item.get("required", True)),
        "sheets": sheet_models,
    }
