"""Natural language router for factor-rankic (legacy) vs factor-lab (deep research)."""
from __future__ import annotations

import re
from typing import Any

from lab_schema import validate_iso_date

LAB_FEATURE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "group_nav": ("分组", "分层", "净值", "多空", "分位组", "五分位", "十分位", "单调性", "quantile", "group nav", "long-short"),
    "ic_decay": ("衰减", "滞后", "ic decay", "decay", "多期ic", "持续性", "半衰期"),
    "rolling_yearly": ("滚动", "分年", "年度", "逐年", "rolling", "yearly"),
    "neutralize": ("中性化", "行业中性", "市值中性", "去风格", "barra", "neutral"),
    "turnover_cost": ("换手", "扣费", "费后", "交易成本", "成本", "费用", "bp", "bps", "turnover", "cost"),
    "multi_pool": ("多池", "跨池", "对照", "对比股票池", "沪深300和中证500", "多股票池"),
    "same_scope": ("同口径", "共同样本", "样本对齐", "same scope"),
    "batch_factors": ("批量", "多因子对比", "横向对比", "因子对比", "batch"),
    "deep_research": ("深度研究", "全面评测", "深度评测", "因子研究", "factor-lab", "factor lab", "研报", "html", "图表"),
}

POOL_ALIASES: tuple[tuple[str, str], ...] = (
    ("全a", "all_a"),
    ("全市场", "all_a"),
    ("all_a", "all_a"),
    ("沪深300", "hs300"),
    ("hs300", "hs300"),
    ("中证500", "zz500"),
    ("zz500", "zz500"),
    ("中证1000", "zz1000"),
    ("zz1000", "zz1000"),
    ("中证2000", "zz2000"),
    ("zz2000", "zz2000"),
    ("创业板", "cyb"),
    ("科创50", "kc50"),
)

FREQ_ALIASES: tuple[tuple[str, str], ...] = (
    ("日频", "daily"),
    ("每日", "daily"),
    ("日度", "daily"),
    ("daily", "daily"),
    ("周频", "weekly"),
    ("每周", "weekly"),
    ("周度", "weekly"),
    ("weekly", "weekly"),
    ("月频", "monthly"),
    ("每月", "monthly"),
    ("月度", "monthly"),
    ("monthly", "monthly"),
    ("季频", "quarterly"),
    ("每季", "quarterly"),
    ("季度", "quarterly"),
    ("quarterly", "quarterly"),
)

# Uppercase factor IDs like ROE_TTM, EP_TTM, MOM_20D, BP, VOL60
FACTOR_ID_RE = re.compile(r"\b([A-Z][A-Z0-9_]{1,39})\b")
NON_FACTOR_TOKENS = {
    "IC", "ICIR", "RANKIC", "NAV", "HTML", "CSV", "EXCEL", "XLSX", "JSON", "PDF",
    "ISO", "UTC", "MCP", "CLI", "API", "SH", "SZ", "BJ", "HS300", "ZZ500", "ZZ1000",
    "ZZ2000", "CSI300", "CSI500", "CSI1000", "ALL_A", "BARRA", "OLS", "BP", "BPS",
    "TOP", "Q1", "Q5", "Q10", "LS", "RAW",
}
STOCK_CODE_RE = re.compile(r"\b(\d{6}\.(?:SH|SZ|BJ))\b", re.IGNORECASE)
ISO_DATE_FIND_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
YEAR_RANGE_RE = re.compile(r"(20\d{2})\s*[年\-~至到]+\s*(20\d{2})\s*年?")
SINGLE_YEAR_RE = re.compile(r"(20\d{2})\s*年(?:\s*([一二三四1-4])\s*季度)?")
QUANTILE_RE = re.compile(r"(?:分\s*(\d{1,2})\s*组|(\d{1,2})\s*分位|quantiles?\s*[=:]?\s*(\d{1,2}))", re.IGNORECASE)
BPS_RE = re.compile(r"(?:(双边|单边|买入|卖出)?\s*(?:费率|成本|手续费)?\s*(\d+(?:\.\d+)?)\s*(?:bp|bps|基点)|(?:(双边|单边)\s*)?万\s*([0-9]+(?:\.[0-9]+)?))", re.IGNORECASE)

QUARTER_MAP = {
    "一": ("01-01", "03-31"), "1": ("01-01", "03-31"),
    "二": ("04-01", "06-30"), "2": ("04-01", "06-30"),
    "三": ("07-01", "09-30"), "3": ("07-01", "09-30"),
    "四": ("10-01", "12-31"), "4": ("10-01", "12-31"),
}


def _extract_dates(text: str) -> tuple[str | None, str | None, list[str]]:
    notes: list[str] = []
    iso_matches = ISO_DATE_FIND_RE.findall(text)
    if len(iso_matches) >= 2:
        d1, d2 = validate_iso_date(iso_matches[0]), validate_iso_date(iso_matches[1])
        return (min(d1, d2), max(d1, d2), notes)
    yr_range = YEAR_RANGE_RE.search(text)
    if yr_range:
        y1, y2 = int(yr_range.group(1)), int(yr_range.group(2))
        return (f"{min(y1, y2)}-01-01", f"{max(y1, y2)}-12-31", notes)
    single_yr = SINGLE_YEAR_RE.search(text)
    if single_yr:
        year, quarter = single_yr.group(1), single_yr.group(2)
        if quarter and quarter in QUARTER_MAP:
            s_md, e_md = QUARTER_MAP[quarter]
            return (f"{year}-{s_md}", f"{year}-{e_md}", notes)
        return (f"{year}-01-01", f"{year}-12-31", notes)
    if len(iso_matches) == 1:
        notes.append(f"仅识别到单个日期 {iso_matches[0]}，请补充完整起止区间。")
    return (None, None, notes)


def _extract_factors(text: str) -> list[str]:
    found: list[str] = []
    seen = set()
    # Mask stock codes so SH/SZ/BJ aren't misread
    cleaned = STOCK_CODE_RE.sub(" ", text)
    for match in FACTOR_ID_RE.findall(cleaned):
        if match in NON_FACTOR_TOKENS:
            continue
        if match not in seen:
            seen.add(match)
            found.append(match)
    return found


def _extract_pools(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    lower = text.lower()
    pools: list[dict[str, Any]] = []
    seen = set()
    for alias, pool_id in POOL_ALIASES:
        if alias in lower and pool_id not in seen:
            seen.add(pool_id)
            pools.append({"name": pool_id, "codes": []})
    custom_codes = sorted({m.upper() for m in STOCK_CODE_RE.findall(text)})
    if custom_codes:
        pools.append({"name": "custom", "codes": custom_codes})
    return pools, custom_codes


def _extract_neutralize(text: str) -> list[str]:
    lower = text.lower()
    has_ind = "行业中性" in text or "行业市值" in text or "行业+市值" in text
    has_cap = "市值中性" in text or "行业市值" in text or "行业+市值" in text
    has_barra = "barra" in lower
    has_generic = "中性化" in text or "neutral" in lower
    modes = ["raw"]
    if has_barra and has_ind:
        modes.append("industry_barra")
    elif has_barra:
        modes.append("barra")
    if has_ind and has_cap:
        modes.append("industry_cap")
    elif has_ind and not has_barra:
        modes.append("industry")
    elif has_cap:
        modes.append("market_cap")
    elif has_generic:
        modes.append("industry_cap")
    return modes


def _extract_cost(text: str) -> tuple[float, float, bool]:
    m = BPS_RE.search(text)
    if not m:
        return 0.0, 0.0, False
    if m.group(2) is not None:
        side = m.group(1) or "单边"
        val = float(m.group(2))
        if side == "双边":
            return val / 2.0, val / 2.0, True
        if side == "买入":
            return val, 0.0, True
        if side == "卖出":
            return 0.0, val, True
        return val, val, True
    side = m.group(3) or "单边"
    val = float(m.group(4))  # 万分之 X = X bps
    if side == "双边":
        return val / 2.0, val / 2.0, True
    return val, val, True


def route_query(query: str) -> dict[str, Any]:
    """Route a natural language request to legacy factor-rankic, factor-lab, or clarification."""
    text = (query or "").strip()
    if not text:
        return {
            "route": "clarification_needed",
            "entry": None,
            "reason": "空查询，无法判断研究意图。",
            "matched_features": [],
            "extracted": {},
            "missing_required": ["factors", "start", "end"],
            "defaults_applied": {},
            "warnings": ["请提供至少一个因子名称/ID 以及观察起止日期。"],
        }

    lower = text.lower()
    matched_features = [
        feat for feat, keywords in LAB_FEATURE_KEYWORDS.items()
        if any(kw in lower for kw in keywords)
    ]

    factors = _extract_factors(text)
    pools, _ = _extract_pools(text)
    start, end, date_notes = _extract_dates(text)

    frequency = None
    for alias, freq in FREQ_ALIASES:
        if alias in lower:
            frequency = freq
            break

    quantiles = None
    qm = QUANTILE_RE.search(text)
    if qm:
        q_str = qm.group(1) or qm.group(2) or qm.group(3)
        if q_str:
            quantiles = int(q_str)
    elif "五分位" in text or "五组" in text:
        quantiles = 5
    elif "十分位" in text or "十组" in text:
        quantiles = 10

    neutralize = _extract_neutralize(text)
    buy_bps, sell_bps, cost_explicit = _extract_cost(text)

    if len(factors) > 1 and "batch_factors" not in matched_features:
        matched_features.append("batch_factors")
    if len(pools) > 1 and "multi_pool" not in matched_features:
        matched_features.append("multi_pool")

    missing_required: list[str] = []
    if not factors:
        missing_required.append("factors")
    if not start or not end:
        missing_required.extend(["start", "end"])

    defaults_applied: dict[str, Any] = {}
    if frequency is None:
        frequency = "monthly"
        defaults_applied["frequency"] = "monthly"
    if not pools:
        pools = [{"name": "all_a", "codes": []}]
        defaults_applied["pools"] = ["all_a"]
    if quantiles is None:
        quantiles = 5
        defaults_applied["quantiles"] = 5
    if not cost_explicit:
        defaults_applied["cost"] = {"buy_bps": 0.0, "sell_bps": 0.0}

    same_scope = True if ("same_scope" in matched_features or len(factors) > 1 or len(pools) > 1) else True

    is_lab = bool(matched_features)
    if missing_required:
        route = "clarification_needed"
        entry = "factor_lab.py" if is_lab else "rankic.py"
        reason = "缺少必要参数，需先向用户确认，不自动猜测因子或日期。"
    elif is_lab:
        route = "factor_lab"
        entry = "factor_lab.py"
        reason = f"识别到深度因子研究特征 ({', '.join(matched_features)})，路由至 factor-lab。"
    else:
        route = "legacy_rankic"
        entry = "rankic.py"
        reason = "仅请求基础单因子 RankIC，保持兼容路由至旧命令 rankic.py。"

    warnings = list(date_notes)
    if not cost_explicit and is_lab:
        warnings.append("未指定交易费率，默认按双边 0 bps（税费前）计算，换手拖累仅作参考。")
    if len(factors) == 0:
        warnings.append("未识别到明确的大写因子 ID（如 ROE_TTM）；若使用中文因子名，请先调用 query_factor_catalog 确认唯一 ID。")

    return {
        "route": route,
        "entry": entry,
        "reason": reason,
        "matched_features": matched_features,
        "extracted": {
            "factors": factors,
            "start": start,
            "end": end,
            "obs_freq": frequency,
            "rebalance_freq": frequency,
            "pools": pools,
            "quantiles": [quantiles],
            "neutralization_modes": neutralize if is_lab else ["raw"],
            "same_scope": same_scope,
            "cost": {"buy_bps": buy_bps, "sell_bps": sell_bps},
        },
        "missing_required": missing_required,
        "defaults_applied": defaults_applied,
        "warnings": warnings,
    }
