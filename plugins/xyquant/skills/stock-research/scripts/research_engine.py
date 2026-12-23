"""Pure stock-research V1 engine: disambiguation, screening freeze, dual-universe ranks, divergence and risks."""

from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "factor-synthesis/scripts"))
from synthesis_core import (
    DIRECTIONS,
    SynthesisError,
    is_a_share,
    iso_date,
    normalize_code,
)
sys.path.pop(0)


VERSION = "stock-research-v1"
ANALYSIS_MODES = ("profile", "diagnosis", "full")
PEER_MIN_FLOOR = 20
MARKET_MIN_DEFAULT = 20
MAX_LAG_DAYS = 7
MAX_FACTORS = 20
UNIFIED_SCORE_POLICY = "disabled_no_unified_buy_sell_score"
CAUSALITY_POLICY = "fact_observation_only_no_fabricated_causality"

DIAGNOSIS_DEFAULT_FACTORS = (
    {"id": "ROE_TTM", "dimension": "profitability_cash"},
    {"id": "EP_TTM", "dimension": "valuation"},
    {"id": "CloseTrend_240D_Reg", "dimension": "price_volume"},
    {"id": "Amount_20D_Avg", "dimension": "price_volume"},
)

DIMENSIONS = {
    "profitability_cash": "盈利与现金流质量",
    "valuation": "估值与盈利质量",
    "efficiency": "营运效率",
    "growth": "成长",
    "price_volume": "量价与规模",
    "other": "其他目录因子",
}

DEFAULT_FACTORS = (
    {"id": "ROE_TTM", "dimension": "profitability_cash"},
    {"id": "CFROE_TTM", "dimension": "profitability_cash"},
    {"id": "OCF2OperProfit_TTM", "dimension": "profitability_cash"},
    {"id": "EP_TTM", "dimension": "valuation"},
    {"id": "EP_TTM_Deducted", "dimension": "valuation"},
    {"id": "InventoryTurnover", "dimension": "efficiency"},
    {"id": "Revenue_TTM_YoY", "dimension": "growth"},
    {"id": "Amount_20D_Avg", "dimension": "price_volume"},
    {"id": "CloseTrend_240D_Reg", "dimension": "price_volume"},
    {"id": "FloatCap", "dimension": "price_volume"},
)

FACTOR_ID_RE = re.compile(r"\w[\w.-]{0,99}")
LABEL_RE = re.compile(r"[\w一-龥][\w .()（）%/·:+_-]{0,119}")
HEX64_RE = re.compile(r"[0-9a-f]{64}")
UNSPECIFIED_UNITS = {"", "unspecified", "unknown", "none", "n/a", "na", "未知", "未明确", "未说明"}
RATIO_UNITS = {"原始比值", "比值", "倍", "倍数", "ratio", "times", "x", "无量纲", "小数"}
PERCENT_UNITS = {"%", "％", "百分比", "百分数", "pct", "percent"}
YUAN_UNIT_MULTIPLIERS = {
    "元": Decimal("1"),
    "人民币元": Decimal("1"),
    "yuan": Decimal("1"),
    "cny": Decimal("1"),
    "万元": Decimal("10000"),
    "千元": Decimal("1000"),
    "亿元": Decimal("100000000"),
}


class ResearchError(SynthesisError):
    """Fixed user-safe contract error."""


class AmbiguousTargetError(ResearchError):
    """Target name cannot be uniquely disambiguated."""

    def __init__(self, message, candidates):
        super().__init__(message)
        self.candidates = candidates


def require(ok, message):
    if not ok:
        raise ResearchError(message)


def stable_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def canonical_digest(value):
    return hashlib.sha256(stable_json(value).encode("utf-8")).hexdigest()


def check_fields(obj, required, optional=(), label_name="输入对象"):
    require(
        isinstance(obj, dict) and set(required) <= obj.keys() <= set(required) | set(optional),
        f"{label_name}字段缺失或包含未支持字段",
    )


def check_int(value, low, high):
    return type(value) is int and low <= value <= high


def clean_label(value, label_name="标签"):
    require(isinstance(value, str) and bool(value.strip()) and len(value.strip()) <= 120, f"{label_name}无效")
    cleaned = " ".join(value.strip().split())
    require(bool(LABEL_RE.fullmatch(cleaned)), f"{label_name}包含不支持的字符")
    return cleaned


def clean_text(value, limit=600, label_name="说明"):
    require(isinstance(value, str) and len(value) <= limit, f"{label_name}长度或类型无效")
    return " ".join(value.strip().split())


def check_factor_id(name):
    require(isinstance(name, str) and bool(FACTOR_ID_RE.fullmatch(name)), f"因子 ID 无效：{name}")
    return name


def parse_decimal(value, label_name="数值"):
    if isinstance(value, bool) or value is None:
        raise ResearchError(f"{label_name}无效")
    text = value.strip() if isinstance(value, str) else str(value)
    require(bool(text) and len(text) <= 48, f"{label_name}格式无效")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ResearchError(f"{label_name}不是有效十进制数") from exc
    require(dec.is_finite(), f"{label_name}必须为有限十进制数")
    return dec, text


def validate_request(request, *, has_screen_trace=False, mode_override=None):
    check_fields(
        request,
        ["target"],
        ["mode", "analysis_mode", "date", "industry", "factors", "peer_min_stocks", "market_min_stocks", "allow_private_upload"],
        "研究请求",
    )
    raw_mode = request.get("mode")
    raw_analysis_mode = request.get("analysis_mode")
    if raw_analysis_mode is not None:
        require(raw_analysis_mode in ANALYSIS_MODES, "analysis_mode 仅支持 profile、diagnosis 或 full")

    if raw_mode is None:
        entry_mode = "screening_trace" if has_screen_trace else "direct"
        analysis_mode = raw_analysis_mode or "profile"
    elif raw_mode in ("direct", "screening_trace"):
        entry_mode = raw_mode
        analysis_mode = raw_analysis_mode or "profile"
    elif raw_mode in ANALYSIS_MODES:
        require(
            raw_analysis_mode is None or raw_analysis_mode == raw_mode,
            "request.mode 与 request.analysis_mode 冲突",
        )
        analysis_mode = raw_mode
        entry_mode = "screening_trace" if has_screen_trace else "direct"
    else:
        raise ResearchError("研究模式仅支持 direct、screening_trace、profile、diagnosis 或 full")

    if mode_override is not None:
        require(mode_override in ANALYSIS_MODES, "CLI --mode 仅支持 profile、diagnosis 或 full")
        analysis_mode = mode_override

    if analysis_mode == "diagnosis":
        require(
            not has_screen_trace and entry_mode != "screening_trace",
            "diagnosis 模式不支持上游选股追溯；如需同时追溯选股榜与持仓诊断，请使用 full 模式",
        )
        entry_mode = "direct"
    elif entry_mode == "screening_trace":
        require(has_screen_trace, "screening_trace 模式必须提供已校验的 factor-screening metadata 和 sha256")
    elif has_screen_trace:
        raise ResearchError("传入了选股追溯元数据，请将 mode 设为 screening_trace、full 或省略 mode")

    target = request["target"]
    check_fields(target, [], ["code", "name"], "研究标的")
    code = target.get("code")
    name = target.get("name")
    require(bool(code) or bool(name), "研究标的必须至少提供股票代码或证券名称")
    if code is not None:
        require(isinstance(code, str) and bool(code.strip()), "股票代码必须为非空字符串")
    if name is not None:
        require(isinstance(name, str) and bool(name.strip()) and len(name.strip()) <= 80, "证券名称无效")

    req_date = request.get("date")
    if req_date is None:
        require(
            entry_mode == "screening_trace" or analysis_mode == "diagnosis",
            "直接画像必须明确 date（固定日期 YYYY-MM-DD 或 latest）",
        )
    elif req_date != "latest":
        iso_date(req_date)

    default_industry = "off" if analysis_mode == "diagnosis" else "mcp-sw1"
    industry = request.get("industry", default_industry)
    require(industry in ("mcp-sw1", "snapshot", "local", "off"), "行业口径仅支持 mcp-sw1、snapshot、local 或 off")

    peer_min = request.get("peer_min_stocks", PEER_MIN_FLOOR)
    require(check_int(peer_min, PEER_MIN_FLOOR, 100000), "申万一级同行打分门槛不得低于 20 只")

    market_min = request.get("market_min_stocks", MARKET_MIN_DEFAULT)
    require(check_int(market_min, 2, 100000), "全市场最低有效样本数须在 2–100000 之间")

    allow_upload = request.get("allow_private_upload", False)
    require(type(allow_upload) is bool, "allow_private_upload 必须为布尔值")
    require(allow_upload is False, "stock-research V1 默认禁止上传私有名单，截面与行业须采用无代码筛选授权查询")

    raw_factors = request.get("factors")
    if raw_factors is None:
        source_defaults = DIAGNOSIS_DEFAULT_FACTORS if analysis_mode == "diagnosis" else DEFAULT_FACTORS
        raw_factors = [dict(item) for item in source_defaults]
    require(isinstance(raw_factors, list) and 1 <= len(raw_factors) <= MAX_FACTORS, "研究因子需为 1–20 项")
    factors = []
    seen = set()
    for item in raw_factors:
        check_fields(item, ["id"], ["dimension", "direction_override"], "因子配置")
        fid = check_factor_id(item["id"])
        require(fid.casefold() not in seen, f"因子重复或大小写冲突：{fid}")
        seen.add(fid.casefold())
        dim = item.get("dimension", "other")
        require(dim in DIMENSIONS, f"未知研究维度：{dim}")
        override = item.get("direction_override")
        if override is not None:
            require(override in DIRECTIONS, f"方向覆盖无效：{override}")
        factors.append({"id": fid, "dimension": dim, "direction_override": override})

    return {
        "mode": entry_mode,
        "analysis_mode": analysis_mode,
        "target": {"code": code.strip() if code else None, "name": " ".join(name.strip().split()) if name else None},
        "date": req_date,
        "industry": industry,
        "factors": factors,
        "peer_min_stocks": peer_min,
        "market_min_stocks": market_min,
        "allow_private_upload": False,
    }


def normalize_securities(entries):
    """Normalize optional security directory entries used for name/code disambiguation."""
    if entries is None:
        return []
    require(isinstance(entries, list) and len(entries) <= 20000, "证券目录须为不超过 20000 条的列表")
    records = []
    by_code = {}
    for row in entries:
        check_fields(row, ["code", "name"], ["aliases", "source", "industry_sw1"], "证券目录条目")
        code = normalize_code(row["code"])
        require(is_a_share(code), f"证券目录包含非有效 A 股代码：{row['code']}")
        name = " ".join(str(row["name"]).strip().split())
        require(bool(name) and len(name) <= 80, f"证券名称无效：{code}")
        aliases = row.get("aliases", [])
        require(isinstance(aliases, list) and all(isinstance(a, str) and a.strip() for a in aliases), "证券别名无效")
        cleaned_aliases = [" ".join(a.strip().split()) for a in aliases]
        record = {
            "code": code,
            "name": name,
            "aliases": cleaned_aliases,
            "source": clean_label(row["source"], "证券目录来源") if row.get("source") else None,
        }
        if code in by_code:
            require(by_code[code]["name"] == name, f"证券目录中同一代码存在冲突名称：{code}")
            continue
        by_code[code] = record
        records.append(record)
    return records


def disambiguate_target(target, securities):
    """Resolve target A-share code and display name strictly without guessing."""
    raw_code = target.get("code")
    raw_name = target.get("name")
    by_code = {item["code"]: item for item in securities}

    if raw_code:
        code = normalize_code(raw_code)
        require(is_a_share(code), f"请输入有效的 A 股代码（如 000001.SZ）：{raw_code}")
        matched = by_code.get(code)
        if raw_name and matched:
            accepted = {matched["name"].casefold(), *(a.casefold() for a in matched["aliases"])}
            require(
                raw_name.casefold() in accepted,
                f"输入代码 {code} 与名称 {raw_name} 不一致（目录名称为 {matched['name']}），请核对后再运行",
            )
        resolved_name = matched["name"] if matched else raw_name
        return {
            "code": code,
            "name": resolved_name,
            "input_code": raw_code,
            "input_name": raw_name,
            "method": "code_verified_with_directory" if matched else "code_direct",
            "directory_matched": matched is not None,
            "directory_source": matched["source"] if matched else None,
            "ambiguous_candidates": [],
        }

    # Resolve by name only
    require(bool(securities), f"按名称「{raw_name}」消歧需要提供证券名称目录（context.securities 或行业快照中的证券名）")
    needle = raw_name.casefold()
    exact = []
    partial = []
    for item in securities:
        names = [item["name"], *item["aliases"]]
        lowered = [n.casefold() for n in names]
        if needle in lowered:
            exact.append(item)
        elif any(needle in n or n in needle for n in lowered):
            partial.append(item)

    if len(exact) == 1:
        hit = exact[0]
        return {
            "code": hit["code"],
            "name": hit["name"],
            "input_code": None,
            "input_name": raw_name,
            "method": "name_exact_unique",
            "directory_matched": True,
            "directory_source": hit["source"],
            "ambiguous_candidates": [],
        }
    if len(exact) > 1:
        candidates = [{"code": x["code"], "name": x["name"]} for x in exact[:20]]
        raise AmbiguousTargetError(f"名称「{raw_name}」精确匹配到 {len(exact)} 只股票，请明确股票代码", candidates)
    if partial:
        candidates = [{"code": x["code"], "name": x["name"]} for x in partial[:20]]
        raise AmbiguousTargetError(
            f"未找到与「{raw_name}」完全一致的证券名称，请从候选列表中确认代码", candidates
        )
    raise ResearchError(f"证券目录中未找到名称「{raw_name}」，请提供明确的 A 股代码或补充证券目录")


def verify_and_freeze_screening(frozen, expected_sha256, target_code, as_of):
    """Verify factor-screening metadata digest and freeze original rank, denominator, contributions and tie group."""
    require(isinstance(frozen, dict), "选股元数据须为 JSON 对象")
    require(isinstance(expected_sha256, str) and bool(HEX64_RE.fullmatch(expected_sha256)), "原选股榜 sha256 格式无效")
    version = frozen.get("version")
    require(version in ("screen-v2", "screen-v1"), f"不支持的选股元数据版本：{version}")
    recorded_sha = frozen.get("sha256")
    require(isinstance(recorded_sha, str) and recorded_sha == expected_sha256, "外部传入的选股摘要与 metadata.json 不一致")
    original = {k: v for k, v in frozen.items() if k != "sha256"}
    require(canonical_digest(original) == expected_sha256, "原选股榜 metadata.json 规范化摘要校验失败，拒绝追溯")

    screen_day = iso_date(frozen.get("day"))
    screen_as_of = iso_date(frozen.get("as_of"))
    require(screen_day <= screen_as_of <= as_of, "原选股榜日期晚于当前研究基准日，拒绝追溯")

    result = frozen.get("result")
    rules = frozen.get("rules")
    require(isinstance(result, dict) and isinstance(rules, dict), "原选股榜缺少 rules 或 result 字段")
    candidates = result.get("candidates", [])
    boundary = result.get("boundary", [])
    require(isinstance(candidates, list) and isinstance(boundary, list), "原选股榜候选或边界列表无效")

    hit = None
    bucket = None
    for row in candidates:
        if normalize_code(row.get("code")) == target_code:
            hit, bucket = row, "candidate"
            break
    if hit is None:
        for row in boundary:
            if normalize_code(row.get("code")) == target_code:
                hit, bucket = row, "boundary"
                break
    require(hit is not None, f"目标股票 {target_code} 不在该选股结果的确定入选或边界待定名单中")

    all_rows = list(candidates) + list(boundary)
    hit_rank = hit.get("rank", hit.get("position"))
    hit_exact = hit.get("exact")
    same_score_rows = [
        row for row in all_rows
        if (hit_exact is not None and row.get("exact") == hit_exact)
        or (hit_exact is None and row.get("rank", row.get("position")) == hit_rank)
    ]
    same_score_codes = [row["code"] for row in same_score_rows]
    boundary_codes = [row["code"] for row in boundary]
    remaining_slots = result.get("remaining_slots")
    if remaining_slots is None and version == "screen-v1":
        remaining_slots = max(0, int(result["top"]) - len(candidates))

    return {
        "verified": True,
        "screen_version": version,
        "screen_sha256": expected_sha256,
        "screen_day": str(screen_day),
        "screen_as_of": str(screen_as_of),
        "screen_lag_days": frozen.get("lag_days"),
        "screen_status": result.get("status"),
        "screen_reason": result.get("reason"),
        "pool_type": rules.get("pool", {}).get("type"),
        "pool_name": rules.get("pool", {}).get("name"),
        "universe_count": result.get("universe"),
        "denominator_common": result.get("common"),
        "minimum": result.get("minimum"),
        "top": result.get("top"),
        "origin_bucket": bucket,
        "rank": hit_rank,
        "position": hit.get("position"),
        "score": hit.get("score"),
        "exact_score": hit_exact,
        "industry_in_screen": hit.get("industry", "未知"),
        "weights": deepcopy(result.get("weights", {})),
        "directions": deepcopy(result.get("directions", {})),
        "contributions": deepcopy(hit.get("contributions", {})),
        "filter_rules": deepcopy(rules.get("conditions", [])),
        "filtered": result.get("filtered"),
        "eligible": result.get("eligible"),
        "conditions": deepcopy(hit.get("conditions", [])),
        "tie_info": {
            "is_boundary_tie": bool(hit.get("boundary")),
            "same_score_count": len(same_score_codes),
            "same_score_codes": same_score_codes,
            "boundary_group_rank": boundary[0].get("rank", boundary[0].get("position")) if boundary else None,
            "boundary_group_count": len(boundary_codes),
            "boundary_group_codes": boundary_codes,
            "remaining_slots": remaining_slots,
        },
        "screen_industry_meta": deepcopy(frozen.get("industry", {})),
    }


def resolve_research_day(req_date, context, as_of, factor_ids, screen_trace=None):
    """Resolve research date. Fixed date NEVER falls back. Latest requires consecutive availability <= 7 days."""
    if req_date is None:
        require(screen_trace is not None, "缺少研究日期")
        day = iso_date(screen_trace["screen_day"])
        require("availability" not in context, "沿用原选股榜固定日期时禁止提供回退记录 availability")
        require(day <= as_of, "原选股榜日期晚于基准日")
        return day, "screen_frozen"

    if req_date == "latest":
        history = context.get("availability")
        require(
            isinstance(history, list) and 1 <= len(history) <= MAX_LAG_DAYS + 1,
            "latest 模式需提供从上海基准日起倒序逐日核查的 availability 记录（最多回查 7 个自然日）",
        )
        req_set = set(factor_ids)
        for i, row in enumerate(history):
            check_fields(row, ["date", "available"], [], "日期可用性记录")
            day = as_of - timedelta(days=i)
            require(
                iso_date(row["date"]) == day
                and isinstance(row["available"], list)
                and set(row["available"]) <= req_set
                and len(set(row["available"])) == len(row["available"]),
                "共同日期证据不连续或因子列表不匹配",
            )
            if set(row["available"]) == req_set:
                require(i == len(history) - 1, "已有较新共同可用日，禁止回退")
                return day, "latest"
        raise ResearchError("近 7 个自然日内没有全部必需因子的已确认共同可用日，停止并请用户指定固定历史日期")

    day = iso_date(req_date)
    require(day <= as_of, "固定研究日期不能晚于基准日")
    require("availability" not in context, "固定研究日期不回退，禁止提供 availability 回退记录")
    return day, "fixed"


DIRECTION_ALIASES = {
    "descending": "descending",
    "ascending": "ascending",
    "unspecified": "unspecified",
    "降序": "descending",
    "升序": "ascending",
    "": "unspecified",
}


def validate_catalog(catalog_raw, factor_specs, research_day):
    """Verify each requested factor against MCP query_factor_catalog metadata (ID, unit, direction, coverage)."""
    require(isinstance(catalog_raw, dict) and bool(catalog_raw), "必须提供按 query_factor_catalog 核对的因子目录元信息")
    verified = {}
    for spec in factor_specs:
        fid = spec["id"]
        entry = catalog_raw.get(fid)
        require(isinstance(entry, dict), f"目录核对缺少因子：{fid}（请先通过 query_factor_catalog 核对精确 ID 与单位）")
        check_fields(
            entry,
            ["id"],
            [
                "direction", "name", "definition", "description", "label", "unit",
                "coverage_start", "coverage_end", "first_date", "last_date",
                "authorized_start", "authorized_end", "catalog_version",
                "category", "frequency", "history_only", "coverage", "coverage_gaps",
                "updated_at", "notes",
            ],
            f"因子目录条目({fid})",
        )
        require(entry["id"] == fid, f"目录条目 ID 与键不一致：{fid} != {entry['id']}")
        raw_dir = entry.get("direction")
        if raw_dir is None:
            cat_dir = "unspecified"
        else:
            require(isinstance(raw_dir, str), f"因子 {fid} 的目录排序方向无效")
            cat_dir = DIRECTION_ALIASES.get(raw_dir.strip())
            require(cat_dir is not None, f"因子 {fid} 的目录排序方向无效：{raw_dir}")
        eff_dir = spec["direction_override"] or (cat_dir if cat_dir in DIRECTIONS else "unspecified")

        raw_unit = entry.get("unit")
        if raw_unit is None:
            unit_norm = ""
        else:
            require(isinstance(raw_unit, str), f"因子 {fid} 单位字段须为字符串或 null")
            unit_norm = " ".join(raw_unit.strip().split())
        unit_confirmed = unit_norm.casefold() not in UNSPECIFIED_UNITS
        unit_display = unit_norm if unit_confirmed else "目录未明确（不猜测）"

        def opt_date(*keys):
            for key in keys:
                val = entry.get(key)
                if val is not None:
                    return str(iso_date(val))
            return None

        cov_start = opt_date("coverage_start", "first_date")
        cov_end = opt_date("coverage_end", "last_date")
        auth_start = opt_date("authorized_start")
        auth_end = opt_date("authorized_end")
        if cov_start and cov_end:
            require(cov_start <= cov_end, f"因子 {fid} 目录覆盖起止日期颠倒")
        if auth_start and auth_end:
            require(auth_start <= auth_end, f"因子 {fid} 授权起止日期颠倒")

        day_str = str(research_day)
        in_coverage = (cov_start is None or cov_start <= day_str) and (cov_end is None or day_str <= cov_end)
        in_authorization = (auth_start is None or auth_start <= day_str) and (auth_end is None or day_str <= auth_end)
        raw_gaps = entry.get("coverage_gaps") or []
        require(isinstance(raw_gaps, list), f"因子 {fid} coverage_gaps 须为列表")

        raw_def = entry.get("definition") or entry.get("description") or entry.get("label")
        raw_name = entry.get("name") or entry.get("label") or fid

        verified[fid] = {
            "id": fid,
            "dimension": spec["dimension"],
            "dimension_label": DIMENSIONS[spec["dimension"]],
            "name": clean_text(raw_name, 160, "因子名称"),
            "definition": clean_text(raw_def, 500, "因子定义") if raw_def else None,
            "category": clean_text(entry["category"], 60, "目录分类") if entry.get("category") else None,
            "frequency": clean_text(entry["frequency"], 60, "目录频率") if entry.get("frequency") else None,
            "unit": unit_norm if unit_confirmed else None,
            "unit_confirmed": unit_confirmed,
            "unit_display": unit_display,
            "catalog_direction": cat_dir,
            "direction": eff_dir,
            "direction_overridden": spec["direction_override"] is not None,
            "coverage_start": cov_start,
            "coverage_end": cov_end,
            "authorized_start": auth_start,
            "authorized_end": auth_end,
            "coverage_gaps": raw_gaps,
            "in_coverage": in_coverage,
            "in_authorization": in_authorization,
            "catalog_version": clean_label(entry["catalog_version"], "目录版本") if entry.get("catalog_version") else None,
        }
    return verified


def _quantile_sorted(sorted_vals, q):
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_vals[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo))


def _rank_in_universe(valid_map, target_code, direction, min_stocks, *, is_peer=False):
    n = len(valid_map)
    if n == 0:
        return {
            "valid_count": 0,
            "rank": None,
            "tie_count": None,
            "score_pct": None,
            "top_position_pct": None,
            "median": None,
            "p25": None,
            "p75": None,
            "status": "insufficient_peers" if is_peer else "no_valid_data",
            "note": f"同行有效 0 只，不足 {min_stocks} 只，不打分" if is_peer else "截面无有效数据",
        }
    sorted_vals = sorted(valid_map.values())
    stats = {
        "p01": _quantile_sorted(sorted_vals, 0.01),
        "p25": _quantile_sorted(sorted_vals, 0.25),
        "median": _quantile_sorted(sorted_vals, 0.5),
        "p75": _quantile_sorted(sorted_vals, 0.75),
        "p99": _quantile_sorted(sorted_vals, 0.99),
    }
    if n < min_stocks:
        return {
            "valid_count": n,
            "rank": None,
            "tie_count": None,
            "score_pct": None,
            "top_position_pct": None,
            **stats,
            "status": "insufficient_peers" if is_peer else "insufficient_sample",
            "note": f"同行有效 {n} 只，不足 {min_stocks} 只，不打分" if is_peer else f"全市场有效 {n} 只，不足 {min_stocks} 只，不打分",
        }
    if direction not in DIRECTIONS:
        return {
            "valid_count": n,
            "rank": None,
            "tie_count": None,
            "score_pct": None,
            "top_position_pct": None,
            **stats,
            "status": "direction_unspecified",
            "note": "目录未明确排序方向，不打分",
        }
    value = valid_map.get(target_code)
    if value is None:
        return {
            "valid_count": n,
            "rank": None,
            "tie_count": None,
            "score_pct": None,
            "top_position_pct": None,
            **stats,
            "status": "target_missing",
            "note": "目标股票该因子缺失或非有限值",
        }
    if direction == "descending":
        better = sum(v > value for v in valid_map.values())
        worse = sum(v < value for v in valid_map.values())
    else:
        better = sum(v < value for v in valid_map.values())
        worse = sum(v > value for v in valid_map.values())
    tied = sum(v == value for v in valid_map.values())
    rank = better + 1
    score_pct = Fraction(100 * (2 * worse + tied - 1), 2 * (n - 1))
    top_pos_pct = Fraction(100 * (2 * better + tied - 1), 2 * (n - 1))
    return {
        "valid_count": n,
        "rank": rank,
        "tie_count": tied,
        "score_pct": round(float(score_pct), 4),
        "top_position_pct": round(float(top_pos_pct), 4),
        "exact_score_pct": str(score_pct),
        **stats,
        "status": "scored",
        "note": None,
    }


def _fmt_bound(value):
    if value is None:
        return "—"
    if value == 0:
        return "0"
    if abs(value) >= 1e-6:
        text = f"{value:.6f}".rstrip("0").rstrip(".")
        return "0" if text in ("", "-0") else text
    return f"{value:.10f}".rstrip("0").rstrip(".")


def _assess_scale_and_anomaly(meta, target_val, market_res):
    """Separate statistical extremes (P1-P99/5xIQR) from source-verification anomalies (formula domain / scale).

    Never guesses unit scaling. Checks revenue YoY lower bound with formula preconditions, confirmed unit,
    and small-sample support (does not require n >= 20).
    """
    if target_val is None:
        return {
            "is_anomaly": False,
            "reasons": [],
            "note": None,
            "is_statistical_extreme": False,
            "statistical_extreme_reasons": [],
        }

    stat_reasons = []
    n = market_res.get("valid_count") or 0
    p01 = market_res.get("p01")
    p25 = market_res.get("p25")
    p75 = market_res.get("p75")
    p99 = market_res.get("p99")
    if n >= 20 and p01 is not None and p99 is not None:
        iqr = (p75 - p25) if (p25 is not None and p75 is not None) else 0.0
        if target_val < p01 or target_val > p99:
            stat_reasons.append(f"原值超出全市场 P1–P99 区间（[{_fmt_bound(p01)}, {_fmt_bound(p99)}]）")
        elif iqr > 0 and (target_val < p25 - 5.0 * iqr or target_val > p75 + 5.0 * iqr):
            stat_reasons.append("原值超出全市场 5×IQR 稳健边界")

    anomaly_reasons = []
    fid_low = meta["id"].casefold()
    desc_text = f"{meta['id']} {meta.get('name') or ''} {meta.get('definition') or ''}"
    desc_low = desc_text.casefold()
    is_rev_yoy = (
        ("revenue" in fid_low and "yoy" in fid_low)
        or ("营业收入" in desc_text and ("去年" in desc_text or "同比" in desc_text or "yoy" in desc_low))
    )
    if is_rev_yoy:
        unit_low = (meta.get("unit") or "").strip().casefold()
        if meta["unit_confirmed"]:
            if unit_low in RATIO_UNITS and target_val < -1.0:
                anomaly_reasons.append(
                    "营收同比在确认「原始比值」单位下低于 -1.0（在当期营业收入非负且上年同期营业收入为正的公式前提下，"
                    "营业收入_TTM/去年营业收入_TTM-1 的理论下界为 -1.0；请核对原始数据源与上年同期分母，不猜测缩放）"
                )
            elif unit_low in PERCENT_UNITS and target_val < -100.0:
                anomaly_reasons.append(
                    "营收同比在确认百分比单位下低于 -100%（在当期营业收入非负且上年同期营业收入为正的公式前提下，"
                    "同比增速理论下界为 -100%；请核对原始数据源与上年同期分母，不猜测缩放）"
                )
        elif target_val < -1.0:
            anomaly_reasons.append(
                "营收同比原值低于 -1.0 且目录未明确单位/缩放（若按「营业收入_TTM/去年营业收入_TTM-1」原始比值公式"
                "且满足当期营收非负、上年营收为正的前提，理论下界为 -1.0；请核对原始数据源与财报，不猜测是否按百分比或其他倍率存储）"
            )

    if not anomaly_reasons:
        return {
            "is_anomaly": False,
            "reasons": [],
            "note": None,
            "is_statistical_extreme": bool(stat_reasons),
            "statistical_extreme_reasons": stat_reasons,
        }

    note = (
        "异常原值需核源且目录未标明缩放或单位：已原样保留，请核对原始数据源与财报，"
        "严禁擅自缩放或据此断言实际涨跌幅，不可编造原因。"
        if not meta["unit_confirmed"]
        else "公式域异常原值需核源：已原样保留，请核对原始数据源、上年同期分母及公司定期报告，严禁擅自缩放或编造原因。"
    )
    return {
        "is_anomaly": True,
        "reasons": anomaly_reasons,
        "note": note,
        "is_statistical_extreme": bool(stat_reasons),
        "statistical_extreme_reasons": stat_reasons,
    }


def analyze_factors(factor_specs, catalog, panels, non_a_counts, target_code, industry_labels, industry_meta,
                    *, peer_min_stocks, market_min_stocks):
    """Evaluate every factor in both authorized full market cross-section and industry peer cross-section."""
    industry_mode = industry_meta.get("mode", "mcp-sw1")
    industry_scheme = industry_meta.get("classification") or ("申万一级" if industry_mode == "mcp-sw1" else "行业分类")
    target_industry = industry_labels.get(target_code) if industry_mode != "off" else None
    peer_codes = (
        {code for code, label_val in industry_labels.items() if label_val == target_industry and is_a_share(code)}
        if target_industry
        else set()
    )

    rows = []
    for spec in factor_specs:
        fid = spec["id"]
        meta = catalog[fid]
        panel = panels.get(fid)
        if panel is None:
            rows.append({
                "id": fid,
                "dimension": meta["dimension"],
                "dimension_label": meta["dimension_label"],
                "name": meta["name"],
                "unit": meta["unit"],
                "unit_confirmed": meta["unit_confirmed"],
                "unit_display": meta["unit_display"],
                "catalog_direction": meta["catalog_direction"],
                "direction": meta["direction"],
                "value": None,
                "value_status": "missing_export",
                "is_anomaly": False,
                "anomaly_reasons": [],
                "scale_anomaly_note": None,
                "is_statistical_extreme": False,
                "statistical_extreme_reasons": [],
                "excluded_non_a": 0,
                "missing_count": None,
                "market": {
                    "valid_count": 0, "rank": None, "tie_count": None,
                    "score_pct": None, "top_position_pct": None,
                    "median": None, "p25": None, "p75": None,
                    "status": "missing_export", "note": "缺少该因子的已校验同日导出",
                },
                "peer": {
                    "classification": industry_scheme,
                    "industry": target_industry,
                    "peer_universe_count": len(peer_codes),
                    "valid_count": 0, "rank": None, "tie_count": None,
                    "score_pct": None, "top_position_pct": None,
                    "median": None, "p25": None, "p75": None,
                    "status": "missing_export", "note": "缺少该因子的已校验同日导出",
                },
            })
            continue

        valid_market = {
            code: float(val) for code, val in panel.items()
            if is_a_share(code) and val is not None and math.isfinite(val)
        }
        missing_count = len(panel) - len(valid_market)
        target_raw = panel.get(target_code)
        if target_code not in panel:
            value_status = "not_in_export"
            target_val = None
        elif target_raw is None or not math.isfinite(target_raw):
            value_status = "no_finite_value"
            target_val = None
        else:
            value_status = "valid"
            target_val = float(target_raw)

        market_res = _rank_in_universe(
            valid_market, target_code, meta["direction"], market_min_stocks, is_peer=False
        )
        if industry_mode == "off":
            peer_res = {
                "classification": industry_scheme,
                "industry": None,
                "peer_universe_count": 0,
                "valid_count": 0, "rank": None, "tie_count": None,
                "score_pct": None, "top_position_pct": None,
                "median": None, "p25": None, "p75": None,
                "status": "industry_disabled",
                "note": "未启用行业同行对比",
            }
        elif not target_industry:
            peer_res = {
                "classification": industry_scheme,
                "industry": None,
                "peer_universe_count": 0,
                "valid_count": 0, "rank": None, "tie_count": None,
                "score_pct": None, "top_position_pct": None,
                "median": None, "p25": None, "p75": None,
                "status": "industry_unknown",
                "note": f"目标股票{industry_scheme}行业未知，不计算同行排名",
            }
        else:
            valid_peer = {code: val for code, val in valid_market.items() if code in peer_codes}
            peer_core = _rank_in_universe(
                valid_peer, target_code, meta["direction"], peer_min_stocks, is_peer=True
            )
            peer_res = {
                "classification": industry_scheme,
                "industry": target_industry,
                "peer_universe_count": len(peer_codes),
                **peer_core,
            }

        anomaly = _assess_scale_and_anomaly(meta, target_val, market_res)
        rows.append({
            "id": fid,
            "dimension": meta["dimension"],
            "dimension_label": meta["dimension_label"],
            "name": meta["name"],
            "unit": meta["unit"],
            "unit_confirmed": meta["unit_confirmed"],
            "unit_display": meta["unit_display"],
            "catalog_direction": meta["catalog_direction"],
            "direction": meta["direction"],
            "value": target_val,
            "value_status": value_status,
            "is_anomaly": anomaly["is_anomaly"],
            "anomaly_reasons": anomaly["reasons"],
            "scale_anomaly_note": anomaly["note"],
            "is_statistical_extreme": anomaly["is_statistical_extreme"],
            "statistical_extreme_reasons": anomaly["statistical_extreme_reasons"],
            "excluded_non_a": non_a_counts.get(fid, 0),
            "missing_count": missing_count,
            "market": market_res,
            "peer": peer_res,
        })
    return rows, target_industry, len(peer_codes)


def parse_financing(payload, target_code, research_day, as_of, float_cap_row=None):
    """Parse stock_financing (balance_yuan) with independent observation date and exact Decimal values."""
    if payload is None:
        return {
            "status": "unavailable",
            "dataset": "stock_financing",
            "metric": "balance_yuan",
            "unit": "元",
            "independent_date": None,
            "balance_yuan_text": None,
            "balance_yuan": None,
            "balance_yi": None,
            "lag_from_research_day": None,
            "lag_from_as_of": None,
            "window_start": None,
            "window_end": None,
            "change_yuan_text": None,
            "change_pct": None,
            "float_cap_ratio_pct": None,
            "float_cap_ratio_note": "无可用融资余额数据",
            "series": [],
            "data_version": None,
            "note": "未提供 stock_financing（balance_yuan）响应数据，不填零",
        }

    require(isinstance(payload, dict), "融资余额输入须为 JSON 对象")
    if "status" in payload:
        require(payload["status"] == "ok", f"融资余额响应状态异常：{payload['status']}")
    require(payload.get("dataset") == "stock_financing", "融资余额响应 dataset 必须为 stock_financing")
    metric = payload.get("metric")
    if metric is None and isinstance(payload.get("query"), dict):
        metric = payload["query"].get("metric")
    require(metric == "balance_yuan", "融资余额响应 metric 必须为 balance_yuan")

    query = payload.get("query")
    if isinstance(query, dict):
        if "dataset" in query:
            require(query["dataset"] == "stock_financing", "融资查询参数 dataset 不匹配")
        if "metric" in query:
            require(query["metric"] == "balance_yuan", "融资查询参数 metric 不匹配")
        q_codes = query.get("codes")
        if q_codes is not None:
            require(isinstance(q_codes, list) and len(q_codes) >= 1, "融资查询 codes 无效")
            norm_q = [normalize_code(c) for c in q_codes]
            require(target_code in norm_q, "融资查询参数 codes 未包含目标股票")

    columns = payload.get("columns")
    rows = payload.get("rows")
    require(isinstance(rows, list), "融资响应缺少 rows 列表")

    # Pagination completeness checks
    require(payload.get("next_offset") is None, "融资余额响应分页未收齐（next_offset 不为空），拒绝使用截断数据")
    require(not payload.get("has_more"), "融资余额响应分页未收齐（has_more 为真），拒绝使用截断数据")
    if "returned_rows" in payload and payload["returned_rows"] is not None:
        require(type(payload["returned_rows"]) is int and payload["returned_rows"] == len(rows), "融资余额响应 returned_rows 与实际行数不一致")
    if "total_rows" in payload and payload["total_rows"] is not None:
        require(type(payload["total_rows"]) is int and len(rows) == payload["total_rows"], "融资余额响应行数未达到 total_rows，分页未收齐")
    if "total" in payload and payload["total"] is not None:
        require(type(payload["total"]) is int and len(rows) == payload["total"], "融资余额响应行数未达到 total，分页未收齐")

    # Unit consistency check against metric='balance_yuan'
    def _validate_yuan_unit(raw_u, field_name):
        require(isinstance(raw_u, str) and bool(raw_u.strip()), f"{field_name}无效")
        cleaned = clean_text(raw_u, 60, field_name)
        u_low = cleaned.casefold()
        has_conflict = any(tok in u_low for tok in ("万", "千", "亿", "百", "%", "％", "股", "手", "美元", "usd", "hkd", "港币"))
        is_yuan = any(tok in u_low for tok in ("元", "yuan", "cny", "rmb"))
        require(is_yuan and not has_conflict, f"融资余额 metric=balance_yuan 与声明单位「{cleaned}」冲突，拒绝换算")
        return cleaned

    unit_text = "元"
    if "unit" in payload and payload["unit"] is not None:
        unit_text = _validate_yuan_unit(payload["unit"], "融资余额单位")
    if isinstance(payload.get("units"), dict):
        for uk, uv in payload["units"].items():
            if normalize_code(uk) == target_code and uv is not None:
                _validate_yuan_unit(uv, f"融资余额单位({uk})")

    parsed_points = []
    seen_dates = set()

    if isinstance(columns, list):
        require(len(columns) >= 2, "融资响应 columns 至少包含日期与代码两列")
        norm_cols = [str(c).strip() for c in columns]
        date_idx = None
        for idx, col in enumerate(norm_cols):
            if col.casefold() in ("date", "trade_date", "交易日期", "日期"):
                date_idx = idx
                break
        require(date_idx is not None, "融资响应 columns 缺少日期列")

        val_idx = None
        for idx, col in enumerate(norm_cols):
            if idx != date_idx and normalize_code(col) == target_code:
                val_idx = idx
                break
        if val_idx is None:
            for idx, col in enumerate(norm_cols):
                if col.casefold() == "balance_yuan":
                    val_idx = idx
                    break
        require(val_idx is not None, f"融资响应 columns 未包含目标股票 {target_code} 或 balance_yuan 列")

        for row in rows:
            if isinstance(row, list):
                require(len(row) == len(norm_cols), "融资行长度与 columns 不一致")
                raw_d, raw_v = row[date_idx], row[val_idx]
            elif isinstance(row, dict):
                raw_d = row.get(norm_cols[date_idx])
                raw_v = row.get(norm_cols[val_idx])
            else:
                raise ResearchError("融资响应行格式无效")
            obs_day = iso_date(str(raw_d)[:10])
            require(obs_day <= research_day, f"融资余额包含晚于研究日 {research_day} 的日期 {obs_day}，禁止未来数据泄露")
            require(obs_day not in seen_dates, f"融资余额存在重复日期：{obs_day}")
            seen_dates.add(obs_day)
            if raw_v is None or (isinstance(raw_v, str) and not raw_v.strip()):
                parsed_points.append({"date": str(obs_day), "balance_yuan_text": None, "balance_yuan": None})
            else:
                dec, text = parse_decimal(raw_v, "融资余额(元)")
                require(dec >= 0, "融资余额不能为负数")
                parsed_points.append({"date": str(obs_day), "balance_yuan_text": text, "balance_yuan": float(dec), "_dec": dec})
    else:
        # Dict-row fallback when columns omitted
        for row in rows:
            require(isinstance(row, dict), "无 columns 时融资响应 rows 须为对象数组")
            raw_d = row.get("date") or row.get("trade_date")
            obs_day = iso_date(str(raw_d)[:10])
            require(obs_day <= research_day, f"融资余额包含晚于研究日 {research_day} 的日期 {obs_day}")
            if "stock_code" in row or "code" in row or "wind_code" in row:
                rc = normalize_code(row.get("stock_code") or row.get("code") or row.get("wind_code"))
                if rc != target_code:
                    continue
            require(obs_day not in seen_dates, f"融资余额存在重复日期：{obs_day}")
            seen_dates.add(obs_day)
            raw_v = row.get(target_code) if target_code in row else row.get("balance_yuan")
            if raw_v is None or (isinstance(raw_v, str) and not raw_v.strip()):
                parsed_points.append({"date": str(obs_day), "balance_yuan_text": None, "balance_yuan": None})
            else:
                dec, text = parse_decimal(raw_v, "融资余额(元)")
                require(dec >= 0, "融资余额不能为负数")
                parsed_points.append({"date": str(obs_day), "balance_yuan_text": text, "balance_yuan": float(dec), "_dec": dec})

    parsed_points.sort(key=lambda item: item["date"])
    valid_points = [p for p in parsed_points if p["balance_yuan"] is not None]
    raw_version = payload.get("data_version") or payload.get("version")
    version = clean_label(raw_version, "融资数据版本") if raw_version else None
    source_latest = str(iso_date(payload["source_latest_date"])) if payload.get("source_latest_date") else None

    if not valid_points:
        return {
            "status": "no_valid_observation",
            "dataset": "stock_financing",
            "metric": "balance_yuan",
            "unit": "元",
            "independent_date": None,
            "balance_yuan_text": None,
            "balance_yuan": None,
            "balance_yi": None,
            "lag_from_research_day": None,
            "lag_from_as_of": None,
            "window_start": parsed_points[0]["date"] if parsed_points else None,
            "window_end": parsed_points[-1]["date"] if parsed_points else None,
            "change_yuan_text": None,
            "change_pct": None,
            "float_cap_ratio_pct": None,
            "float_cap_ratio_note": "无有效融资余额记录",
            "series": [{"date": p["date"], "balance_yuan_text": p["balance_yuan_text"], "balance_yuan": p["balance_yuan"]} for p in parsed_points],
            "data_version": version,
            "note": f"截至 {research_day} 无有效融资余额数值，不填零",
        }

    latest = valid_points[-1]
    fin_day = iso_date(latest["date"])
    latest_dec = latest["_dec"]
    lag_research = (research_day - fin_day).days
    lag_as_of = (as_of - fin_day).days

    change_text = None
    change_pct = None
    earliest_date = valid_points[0]["date"]
    if len(valid_points) >= 2:
        first_dec = valid_points[0]["_dec"]
        diff_dec = latest_dec - first_dec
        change_text = format(diff_dec, "f")
        if first_dec > 0:
            change_pct = round(float((diff_dec / first_dec) * Decimal("100")), 4)

    ratio_pct = None
    ratio_note = "未提供 FloatCap 数值，不计算融资余额占流通市值比例"
    if float_cap_row is not None and float_cap_row.get("value") is not None:
        unit_key = (float_cap_row.get("unit") or "").strip().casefold()
        if float_cap_row.get("unit_confirmed") and unit_key in YUAN_UNIT_MULTIPLIERS and float_cap_row["value"] > 0:
            cap_yuan = Decimal(str(float_cap_row["value"])) * YUAN_UNIT_MULTIPLIERS[unit_key]
            ratio_pct = round(float((latest_dec / cap_yuan) * Decimal("100")), 4)
            ratio_note = f"按确认单位（FloatCap 单位：{float_cap_row['unit']}）折算元口径对比"
        else:
            ratio_note = "因 FloatCap 目录单位未明确为金额单位，遵守不猜测原则，不推算融资余额占流通市值比例"

    clean_series = [
        {"date": p["date"], "balance_yuan_text": p["balance_yuan_text"], "balance_yuan": p["balance_yuan"]}
        for p in parsed_points
    ]
    return {
        "status": "available",
        "dataset": "stock_financing",
        "metric": "balance_yuan",
        "unit": unit_text,
        "independent_date": latest["date"],
        "source_latest_date": source_latest,
        "balance_yuan_text": latest["balance_yuan_text"],
        "balance_yuan": latest["balance_yuan"],
        "balance_yi": round(float(latest_dec / Decimal("100000000")), 4),
        "lag_from_research_day": lag_research,
        "lag_from_as_of": lag_as_of,
        "window_start": earliest_date,
        "window_end": latest["date"],
        "change_yuan_text": change_text,
        "change_pct": change_pct,
        "float_cap_ratio_pct": ratio_pct,
        "float_cap_ratio_note": ratio_note,
        "series": clean_series,
        "data_version": version,
        "note": (
            f"独立标日 {latest['date']} 与研究日 {research_day} 一致"
            if lag_research == 0
            else f"独立标日 {latest['date']}，早于研究日 {research_day} 共 {lag_research} 个自然日"
        ),
    }


def _same_confirmed_unit(a, b):
    return (
        a is not None
        and b is not None
        and a.get("unit_confirmed")
        and b.get("unit_confirmed")
        and a.get("unit") == b.get("unit")
    )


def analyze_quality_and_divergence(factor_rows, industry_scheme="申万一级"):
    """Objective cross-indicator checks for cash-flow divergence, deducted earnings gap and inventory efficiency.

    Only evaluates checks whose required factors were actually requested; never reports unrequested factors as missing.
    """
    by_id = {row["id"]: row for row in factor_rows}
    roe = by_id.get("ROE_TTM")
    cfroe = by_id.get("CFROE_TTM")
    ocf = by_id.get("OCF2OperProfit_TTM")
    ep = by_id.get("EP_TTM")
    ep_ded = by_id.get("EP_TTM_Deducted")
    inv = by_id.get("InventoryTurnover")

    checks = []

    # 1. ROE_TTM vs CFROE_TTM (only when both were requested)
    if roe is not None and cfroe is not None:
        if roe["value"] is not None and cfroe["value"] is not None:
            same_unit = _same_confirmed_unit(roe, cfroe)
            spread = (cfroe["value"] - roe["value"]) if same_unit else None
            ratio = (cfroe["value"] / roe["value"]) if (same_unit and roe["value"] > 0) else None
            m_roe = roe["market"]["score_pct"]
            m_cf = cfroe["market"]["score_pct"]
            rank_gap = round(m_cf - m_roe, 2) if (m_roe is not None and m_cf is not None) else None

            if roe["value"] > 0 and cfroe["value"] <= 0:
                state = "severe_divergence"
                summary = (
                    f"账面 ROE_TTM 为正（{_fmt_bound(roe['value'])}），但现金 CFROE_TTM 为非正（{_fmt_bound(cfroe['value'])}），"
                    "账面盈利尚未体现为正现金回报，存在显著现金流背离。"
                )
                severity = "high"
            elif (ratio is not None and ratio < 0.5) or (rank_gap is not None and rank_gap <= -25.0):
                state = "moderate_divergence"
                summary = (
                    f"CFROE_TTM 相对 ROE_TTM 明显偏弱"
                    + (f"（同单位比值 {ratio:.2f}）" if ratio is not None else "")
                    + (f"（全市场方向分位差 {rank_gap:+.2f} 分位点）" if rank_gap is not None else "")
                    + "，存在盈利现金转化背离迹象。"
                )
                severity = "medium"
            elif roe["value"] > 0 and cfroe["value"] > 0 and ((ratio is not None and ratio >= 0.8) or (rank_gap is not None and rank_gap >= -10.0)):
                state = "aligned_positive"
                summary = "ROE_TTM 与 CFROE_TTM 均为正且截面位置大致匹配，未见明显账面/现金反向背离；仍需结合资本开支与周期核查。"
                severity = "info"
            else:
                state = "mixed_observation"
                summary = (
                    f"ROE_TTM={_fmt_bound(roe['value'])}、CFROE_TTM={_fmt_bound(cfroe['value'])}"
                    + ("" if same_unit else "（两项单位未同口径确认，未做原值相减，仅作方向分位对照）")
                    + "。"
                )
                severity = "info"

            checks.append({
                "key": "roe_vs_cfroe",
                "title": "账面盈利与现金盈利对照（ROE_TTM vs CFROE_TTM）",
                "status": state,
                "severity": severity,
                "same_confirmed_unit": same_unit,
                "spread": spread,
                "ratio": ratio,
                "market_score_pct_gap": rank_gap,
                "summary": summary,
                "verification_items": [
                    "核查最新财报经营现金流与自由现金流构成（资本开支、营运资金占用）",
                    "核查应收账款、存货及应付账款变动对现金回收的影响",
                ],
            })
        else:
            checks.append({
                "key": "roe_vs_cfroe",
                "title": "账面盈利与现金盈利对照（ROE_TTM vs CFROE_TTM）",
                "status": "incomplete",
                "severity": "medium",
                "same_confirmed_unit": False,
                "spread": None,
                "ratio": None,
                "market_score_pct_gap": None,
                "summary": "ROE_TTM 或 CFROE_TTM 缺失，无法完成账面与现金盈利对照。",
                "verification_items": ["补齐 ROE_TTM 与 CFROE_TTM 同日导出或核查财报原值"],
            })

    # 2. OCF2OperProfit_TTM (only when requested)
    if ocf is not None:
        if ocf["value"] is not None:
            unit_low = (ocf.get("unit") or "").strip().casefold()
            top_pos = ocf["market"]["top_position_pct"]
            if ocf["value"] <= 0:
                state, severity = "negative_cash_conversion", "high"
                summary = f"OCF2OperProfit_TTM 为 {_fmt_bound(ocf['value'])}（非正），经营现金流未对营业利润形成正覆盖，现金转化承压。"
            elif ocf["unit_confirmed"] and unit_low in RATIO_UNITS and ocf["value"] < 0.7:
                state, severity = "weak_cash_conversion", "medium"
                summary = f"OCF2OperProfit_TTM 为 {_fmt_bound(ocf['value'])}（确认单位：{ocf['unit']}），低于 0.7 参照位，经营现金流覆盖营业利润偏弱。"
            elif ocf["unit_confirmed"] and unit_low in PERCENT_UNITS and ocf["value"] < 70.0:
                state, severity = "weak_cash_conversion", "medium"
                summary = f"OCF2OperProfit_TTM 为 {_fmt_bound(ocf['value'])}（确认单位：{ocf['unit']}），低于 70% 参照位，经营现金流覆盖营业利润偏弱。"
            elif top_pos is not None and top_pos >= 70.0:
                state, severity = "weak_percentile", "medium"
                summary = f"OCF2OperProfit_TTM 全市场靠前位置为 {top_pos:.2f}%（后 30% 区间），相对全市场经营现金流覆盖偏弱。"
            else:
                state, severity = "observed_positive", "info"
                summary = (
                    f"OCF2OperProfit_TTM 原值为 {_fmt_bound(ocf['value'])}（单位：{ocf['unit_display']}）"
                    + (f"，全市场方向分位 {ocf['market']['score_pct']:.2f}" if ocf["market"]["score_pct"] is not None else "")
                    + "。"
                )
            checks.append({
                "key": "ocf_to_oper_profit",
                "title": "经营现金流对营业利润覆盖（OCF2OperProfit_TTM）",
                "status": state,
                "severity": severity,
                "value": ocf["value"],
                "unit_display": ocf["unit_display"],
                "market_score_pct": ocf["market"]["score_pct"],
                "summary": summary,
                "verification_items": [
                    "核对经营性现金流净额与营业利润差额来源（折旧摊销、信用减值、存货与应收变动）",
                    "核查是否存在季节性回款或集中备货导致的阶段性现金流出",
                ],
            })
        else:
            checks.append({
                "key": "ocf_to_oper_profit",
                "title": "经营现金流对营业利润覆盖（OCF2OperProfit_TTM）",
                "status": "incomplete",
                "severity": "medium",
                "value": None,
                "unit_display": ocf["unit_display"],
                "market_score_pct": None,
                "summary": "OCF2OperProfit_TTM 缺失，无法检验经营现金流对营业利润的覆盖情况。",
                "verification_items": ["补齐 OCF2OperProfit_TTM 或核查最近四个季度现金流量表"],
            })

    # 3. EP_TTM vs EP_TTM_Deducted (only when both were requested)
    if ep is not None and ep_ded is not None:
        if ep["value"] is not None and ep_ded["value"] is not None:
            same_unit = _same_confirmed_unit(ep, ep_ded)
            spread = (ep_ded["value"] - ep["value"]) if same_unit else None
            ratio = (ep_ded["value"] / ep["value"]) if (same_unit and ep["value"] > 0) else None
            m_ep = ep["market"]["score_pct"]
            m_ded = ep_ded["market"]["score_pct"]
            rank_gap = round(m_ded - m_ep, 2) if (m_ep is not None and m_ded is not None) else None

            if ep["value"] > 0 and ep_ded["value"] <= 0:
                state, severity = "deducted_turned_negative", "high"
                summary = (
                    f"EP_TTM 为正（{_fmt_bound(ep['value'])}）但扣非 EP_TTM_Deducted 为非正（{_fmt_bound(ep_ded['value'])}），"
                    "盈利显著依赖非经常性损益，需重点核查主业盈利质量。"
                )
            elif (ratio is not None and ratio < 0.75) or (rank_gap is not None and rank_gap <= -20.0):
                state, severity = "non_recurring_gap", "medium"
                summary = (
                    "扣非 EP_TTM_Deducted 明显低于 EP_TTM"
                    + (f"（扣非/归母比值 {ratio:.2f}）" if ratio is not None else "")
                    + (f"（全市场方向分位差 {rank_gap:+.2f} 分位点）" if rank_gap is not None else "")
                    + "，需核查非经常性损益占比。"
                )
            else:
                state, severity = "aligned", "info"
                summary = (
                    f"EP_TTM={_fmt_bound(ep['value'])}、EP_TTM_Deducted={_fmt_bound(ep_ded['value'])}，"
                    + (f"扣非与归母同口径接近（比值 {ratio:.2f}）。" if ratio is not None else "两项截面位置大体一致。")
                )
            checks.append({
                "key": "ep_vs_deducted",
                "title": "归母与扣非盈利估值对照（EP_TTM vs EP_TTM_Deducted）",
                "status": state,
                "severity": severity,
                "same_confirmed_unit": same_unit,
                "spread": spread,
                "ratio": ratio,
                "market_score_pct_gap": rank_gap,
                "summary": summary,
                "verification_items": [
                    "核查财报非经常性损益明细（政府补助、投资收益、公允价值变动、资产处置损益）",
                ],
            })
        else:
            checks.append({
                "key": "ep_vs_deducted",
                "title": "归母与扣非盈利估值对照（EP_TTM vs EP_TTM_Deducted）",
                "status": "incomplete",
                "severity": "medium",
                "same_confirmed_unit": False,
                "spread": None,
                "ratio": None,
                "market_score_pct_gap": None,
                "summary": "EP_TTM 或 EP_TTM_Deducted 缺失，无法对比归母与扣非盈利估值。",
                "verification_items": ["补齐 EP_TTM 与 EP_TTM_Deducted 或查阅扣非净利润附注"],
            })

    # 4. InventoryTurnover cross-observation (only when requested)
    if inv is not None:
        if inv["value"] is not None:
            m_top = inv["market"]["top_position_pct"]
            p_top = inv["peer"]["top_position_pct"]
            cash_stressed = any(
                c["key"] in ("roe_vs_cfroe", "ocf_to_oper_profit") and c["severity"] in ("high", "medium")
                and c["status"] != "incomplete"
                for c in checks
            )
            weak_inv = (p_top is not None and p_top >= 70.0) or (p_top is None and m_top is not None and m_top >= 70.0)
            if weak_inv and cash_stressed:
                state, severity = "slow_turnover_with_cash_stress", "medium"
                summary = (
                    f"InventoryTurnover（原值 {_fmt_bound(inv['value'])}）处于后 30% 区间，且同期观测到现金流偏弱信号；"
                    "二者在数据上并存，不直接推断因果，建议重点核查存货结构、库龄及跌价准备。"
                )
            elif weak_inv:
                state, severity = "slow_turnover", "info"
                summary = f"InventoryTurnover（原值 {_fmt_bound(inv['value'])}）相对截面偏慢，建议结合行业备货属性核查存货周转。"
            else:
                state, severity = "observed", "info"
                summary = (
                    f"InventoryTurnover 原值为 {_fmt_bound(inv['value'])}（单位：{inv['unit_display']}）"
                    + (f"，全市场方向分位 {inv['market']['score_pct']:.2f}" if inv["market"]["score_pct"] is not None else "")
                    + (f"，{industry_scheme}同行方向分位 {inv['peer']['score_pct']:.2f}" if inv["peer"]["score_pct"] is not None else "")
                    + "。"
                )
            checks.append({
                "key": "inventory_turnover",
                "title": "存货周转效率观察（InventoryTurnover）",
                "status": state,
                "severity": severity,
                "value": inv["value"],
                "market_score_pct": inv["market"]["score_pct"],
                "peer_score_pct": inv["peer"]["score_pct"],
                "summary": summary,
                "verification_items": [
                    "核查存货明细（原材料、在产品、库存商品）与跌价准备计提比例",
                    "核查存货周转变化与上游采购/下游交付周期的关系",
                ],
            })
        else:
            checks.append({
                "key": "inventory_turnover",
                "title": "存货周转效率观察（InventoryTurnover）",
                "status": "incomplete",
                "severity": "info",
                "value": None,
                "market_score_pct": None,
                "peer_score_pct": None,
                "summary": "InventoryTurnover 缺失，无法评估存货周转截面位置。",
                "verification_items": ["确认所属行业是否适用存货周转率，或核查资产负债表存货附注"],
            })

    return checks


def build_risks(research_day, as_of, factor_rows, catalog, industry_meta, target_industry,
                financing, divergence_checks, screen_trace, peer_min_stocks):
    """Build structured verification risk checklist; never fabricate causality."""
    risks = []
    alerts = []
    seq = 1

    def add(code, category, severity, title, evidence, action):
        nonlocal seq
        risks.append({
            "risk_id": f"R{seq:02d}",
            "code": code,
            "category": category,
            "severity": severity,
            "title": title,
            "evidence": evidence,
            "verification_action": action,
            "causality_note": "仅反映量化与口径观测，不构成因果断言或买卖建议",
        })
        seq += 1

    lag_days = (as_of - research_day).days
    if lag_days > MAX_LAG_DAYS:
        msg = f"研究日 {research_day} 相对基准日 {as_of} 滞后 {lag_days} 个自然日（超过 7 天告警阈值）。"
        alerts.append({"code": "data_lag_gt_7d", "severity": "high", "message": msg})
        add("R-LAG-RESEARCH", "数据时效", "high", "研究截面滞后超过 7 个自然日", msg,
            "核实更新后的交易日截面是否已有授权数据，固定历史日复盘请明确时点局限。")

    if financing["status"] != "available":
        add("R-FINANCING-MISSING", "融资数据", "medium", "个股融资余额不可用",
            financing["note"], "核实该股是否为融资融券标的及 query_market_observation(stock_financing) 授权覆盖。")
    else:
        if financing["lag_from_as_of"] > MAX_LAG_DAYS or financing["lag_from_research_day"] > MAX_LAG_DAYS:
            msg = (
                f"stock_financing 独立标日 {financing['independent_date']} 相对研究日滞后 {financing['lag_from_research_day']} 天、"
                f"相对基准日滞后 {financing['lag_from_as_of']} 天（超过 7 天告警阈值）。"
            )
            alerts.append({"code": "financing_lag_gt_7d", "severity": "high", "message": msg})
            add("R-LAG-FINANCING", "数据时效", "high", "个股融资余额滞后超过 7 个自然日", msg,
                "核对交易所最新两融披露日及当前账号的数据更新时点。")
        elif financing["lag_from_research_day"] > 0:
            add("R-FINANCING-DATE-DIFF", "数据时效", "info", "融资余额独立标日早于研究日",
                financing["note"], "对比融资余额与因子截面时注意二者日期差。")
        change_note = (
            f"，区间（{financing['window_start']} 至 {financing['window_end']}）变动 {financing['change_yuan_text']} 元"
            + (f"（{financing['change_pct']:+.2f}%）" if financing["change_pct"] is not None else "")
            if financing["change_yuan_text"] is not None
            else ""
        )
        add("R-FINANCING-CHECK", "杠杆与资金", "info", "两融余额水平及短期变化待核查",
            f"独立标日 {financing['independent_date']} 融资余额 {financing['balance_yuan_text']} 元（约 {financing['balance_yi']:.2f} 亿元）{change_note}。",
            "结合融资买入额、融资占流通市值与担保比例规则核查杠杆拥挤度。")

    ind_mode = industry_meta.get("mode")
    ind_scheme = industry_meta.get("classification") or ("申万一级" if ind_mode == "mcp-sw1" else "行业分类")
    ind_date = industry_meta.get("date")
    if ind_mode == "off":
        add("R-INDUSTRY-OFF", "行业同行", "medium", "已关闭行业同行对比",
            "规则将 industry 设为 off，未执行行业同行排名。", "如需同行横向位置，请启用 mcp-sw1 并重新执行。")
    elif not target_industry:
        add("R-INDUSTRY-UNKNOWN", "行业同行", "medium", f"目标股票{ind_scheme}行业未知",
            f"行业快照（{industry_meta.get('source', '未知')} {ind_date or '无日期'}）未包含目标股票有效{ind_scheme}分类。",
            "核对目标股票上市日期、行业归属调整及快照覆盖范围。")
    elif ind_date:
        ind_lag_research = (research_day - iso_date(ind_date)).days
        ind_lag_as_of = (as_of - iso_date(ind_date)).days
        if ind_lag_research > 31 or ind_lag_as_of > 31:
            msg = f"{ind_scheme}行业快照日期为 {ind_date}，距研究日 {ind_lag_research} 天，行业分类可能滞后于最新调样。"
            alerts.append({"code": "industry_snapshot_lag", "severity": "medium", "message": msg})
            add("R-LAG-INDUSTRY", "数据时效", "medium", f"{ind_scheme}行业快照滞后较久", msg,
                f"核对快照日后是否存在主营业务变更或{ind_scheme}行业重新分类。")
        elif ind_lag_research > 0:
            add("R-INDUSTRY-DATE-NOTE", "行业同行", "info", f"{ind_scheme}行业快照为历史最近截面",
                f"{ind_scheme}行业快照日期 {ind_date}（不晚于研究日 {research_day}，间隔 {ind_lag_research} 天）。",
                "核对期间是否发生行业归属调整。")

    missing_factors = [r["id"] for r in factor_rows if r["value_status"] != "valid"]
    if missing_factors:
        add("R-MISSING-FACTORS", "数据缺失", "high" if len(missing_factors) >= 3 else "medium",
            f"存在 {len(missing_factors)} 项研究因子缺数或未覆盖",
            "缺失因子：" + "、".join(f"{r['id']}({r['value_status']})" for r in factor_rows if r["value_status"] != "valid"),
            "核查账号授权日期、因子覆盖范围及该公司最近一期财报/行情披露状态，禁止以 0 替代。")

    unconfirmed_units = [r["id"] for r in factor_rows if not r["unit_confirmed"]]
    if unconfirmed_units:
        add("R-UNIT-UNSPECIFIED", "口径核对", "medium",
            f"存在 {len(unconfirmed_units)} 项因子目录未明确单位或数值缩放（未猜测换算）",
            "未明确单位因子：" + "、".join(unconfirmed_units),
            "使用原值前请向数据源确认精确存储单位与缩放口径；融资余额（元）与无单位 FloatCap 不得相除，程序未执行自动换算。")

    anomalies = [r for r in factor_rows if r.get("is_anomaly")]
    if anomalies:
        detail = "；".join(
            f"{r['id']} 原值={repr(r['value'])}（{'，'.join(r['anomaly_reasons'])}）"
            for r in anomalies
        )
        add("R-ANOMALY-SCALE", "异常值与量纲核源", "high",
            f"存在 {len(anomalies)} 项公式域/量纲异常原值需核源（已原样保留，禁止擅自缩放）",
            detail,
            "请直接核对原始数据源与公司定期报告附注；严禁擅自缩放或据此断言实际业务/营收涨跌幅，不可编造原因。")

    unspecified_dirs = [r["id"] for r in factor_rows if r["direction"] not in DIRECTIONS]
    if unspecified_dirs:
        add("R-DIRECTION-UNSPECIFIED", "口径核对", "medium",
            f"存在 {len(unspecified_dirs)} 项因子目录未明确排序方向（未打分）",
            "未明确方向因子：" + "、".join(unspecified_dirs),
            "确认业务排序方向后可通过 direction_override 显式指定。")

    cov_gaps = [
        fid for fid, m in catalog.items()
        if not m["in_coverage"] or not m["in_authorization"]
    ]
    if cov_gaps:
        add("R-CATALOG-WINDOW", "授权与覆盖", "medium", "研究日超出部分因子的目录声明覆盖或授权区间",
            "涉及因子：" + "、".join(cov_gaps), "复核 query_factor_catalog 的有效覆盖与授权止日。")

    peer_lt20 = [r for r in factor_rows if r["peer"]["status"] == "insufficient_peers"]
    if peer_lt20:
        detail = "；".join(f"{r['id']}({r['peer']['valid_count']}只)" for r in peer_lt20)
        add("R-PEER-LT20", "行业同行", "medium",
            f"{len(peer_lt20)} 项因子{ind_scheme}同行有效不足 {peer_min_stocks} 只，未打同行分",
            f"所属行业 {target_industry or '未知'} 同日有效不足门槛：{detail}",
            "小样本同行分位不稳定，程序按硬规则不打分，请结合全市场位置与财报绝对值人工评估。")

    market_lt20 = [r for r in factor_rows if r["market"]["status"] == "insufficient_sample"]
    if market_lt20:
        detail = "；".join(f"{r['id']}({r['market']['valid_count']}只)" for r in market_lt20)
        add("R-MARKET-LT20", "全市场样本", "high", "全市场授权截面有效样本不足门槛，未打分",
            f"样本不足因子：{detail}", "核查该日是否为非交易日、导出不完整或账号授权范围受限。")

    for check in divergence_checks:
        if check["severity"] in ("high", "medium") and check["status"] != "incomplete":
            add(f"R-QUAL-{check['key'].upper()}", "盈利与现金流质量", check["severity"],
                check["title"], check["summary"], "；".join(check["verification_items"]))

    if screen_trace:
        if screen_trace["origin_bucket"] == "boundary":
            tie = screen_trace["tie_info"]
            add("R-SCREEN-BOUNDARY", "选股追溯", "medium", "上游选股榜中属于跨界同分待定（非确定入选）",
                f"原榜（{screen_trace['screen_day']}）并列第 {tie['boundary_group_rank']} 名，共 {tie['boundary_group_count']} 只待定，剩余名额 {tie['remaining_slots']}。",
                "人工核对同分组其他股票与上游选股条件，不可将该股视为原榜确定入选名单。")
        if screen_trace["screen_day"] != str(research_day):
            add("R-SCREEN-DATE-DIFF", "选股追溯", "medium", "研究日与上游冻结选股榜日期不一致",
                f"原选股榜冻结日期为 {screen_trace['screen_day']}，本次深度研究截面日期为 {research_day}。",
                "注意跨期截面变化，原榜排名与贡献仍按原榜日期冻结展示。")

    add("R-UNVERIFIED-TRADING", "合规与未核实项", "info", "未核实交易状态、公司公告及治理风险",
        "本工具仅处理授权量化因子截面、行业快照与融资余额，未自动核查停复牌、ST/退市风险、涨跌停、成交冲击、股东质押减持、诉讼及最新临时公告。",
        "决策前务必查阅交易所正式公告、最新定期报告附注及实时行情交易状态。")

    return risks, alerts


def evaluate_research(request, context, panels, non_a_counts, industry_labels, industry_meta,
                      financing_payload, as_of, screen_trace=None, diagnosis_result=None):
    """Run the complete deterministic stock-research V1 calculation."""
    securities = normalize_securities(context.get("securities"))
    disambiguation = disambiguate_target(request["target"], securities)
    target_code = disambiguation["code"]

    factor_ids = [item["id"] for item in request["factors"]]
    research_day, date_mode = resolve_research_day(
        request["date"], context, as_of, factor_ids, screen_trace=screen_trace
    )
    catalog = validate_catalog(context.get("catalog"), request["factors"], research_day)
    factor_rows, target_industry, peer_universe_count = analyze_factors(
        request["factors"],
        catalog,
        panels,
        non_a_counts,
        target_code,
        industry_labels,
        industry_meta,
        peer_min_stocks=request["peer_min_stocks"],
        market_min_stocks=request["market_min_stocks"],
    )
    ind_scheme = industry_meta.get("classification") or ("申万一级" if industry_meta.get("mode") == "mcp-sw1" else "行业分类")
    is_sw1 = "申万" in ind_scheme
    float_cap_row = next((row for row in factor_rows if row["id"] == "FloatCap"), None)
    financing = parse_financing(financing_payload, target_code, research_day, as_of, float_cap_row=float_cap_row)
    divergence = analyze_quality_and_divergence(factor_rows, industry_scheme=ind_scheme)
    risks, alerts = build_risks(
        research_day, as_of, factor_rows, catalog, industry_meta, target_industry,
        financing, divergence, screen_trace, request["peer_min_stocks"],
    )

    valid_factor_count = sum(1 for r in factor_rows if r["value_status"] == "valid")
    market_scored_count = sum(1 for r in factor_rows if r["market"]["status"] == "scored")
    peer_scored_count = sum(1 for r in factor_rows if r["peer"]["status"] == "scored")
    peer_lt20_count = sum(1 for r in factor_rows if r["peer"]["status"] == "insufficient_peers")
    missing_factor_count = len(factor_rows) - valid_factor_count

    any_data = valid_factor_count > 0 or financing["status"] == "available"
    complete_data = (
        missing_factor_count == 0
        and market_scored_count == len(factor_rows)
        and financing["status"] == "available"
        and (industry_meta.get("mode") == "off" or target_industry is not None)
    )
    if not any_data:
        status = "no_result"
    elif complete_data:
        status = "success"
    else:
        status = "partial_success"

    risk_counts = {
        "high": sum(1 for r in risks if r["severity"] == "high"),
        "medium": sum(1 for r in risks if r["severity"] == "medium"),
        "info": sum(1 for r in risks if r["severity"] == "info"),
        "total": len(risks),
    }

    analysis_mode = request.get("analysis_mode", "profile")
    output = {
        "version": VERSION,
        "status": status,
        "mode": request["mode"],
        "analysis_mode": analysis_mode,
        "date_mode": date_mode,
        "research_day": str(research_day),
        "as_of": str(as_of),
        "lag_days": (as_of - research_day).days,
        "target": {
            "code": target_code,
            "name": disambiguation["name"] or "简称待核实",
            "industry": target_industry or "未知",
            "industry_classification": ind_scheme,
            "industry_sw1": (target_industry or "未知") if is_sw1 else None,
            "peer_universe_count": peer_universe_count,
        },
        "disambiguation": disambiguation,
        "screening_trace": screen_trace,
        "policy": {
            "unified_score": UNIFIED_SCORE_POLICY,
            "causality": CAUSALITY_POLICY,
            "fixed_date_fallback": False,
            "lag_alert_threshold_days": MAX_LAG_DAYS,
            "peer_min_stocks": request["peer_min_stocks"],
            "market_min_stocks": request["market_min_stocks"],
            "private_list_upload": False,
            "diagnosis_isolated_from_profile": True,
        },
        "industry_meta": industry_meta,
        "catalog": catalog,
        "factors": factor_rows,
        "financing": financing,
        "divergence": divergence,
        "risks": risks,
        "alerts": alerts,
        "coverage_summary": {
            "requested_factors": len(factor_rows),
            "valid_factors": valid_factor_count,
            "missing_factors": missing_factor_count,
            "market_scored_factors": market_scored_count,
            "peer_scored_factors": peer_scored_count,
            "peer_withheld_lt20_factors": peer_lt20_count,
            "financing_status": financing["status"],
        },
        "risk_counts": risk_counts,
    }
    if analysis_mode == "full" and diagnosis_result is not None:
        output["diagnosis"] = diagnosis_result
    return output
