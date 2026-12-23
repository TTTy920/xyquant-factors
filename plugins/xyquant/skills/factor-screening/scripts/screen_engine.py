"""Pure screen rules, exact ranks, audit counts and snapshot selection."""

from datetime import timedelta
from fractions import Fraction
import math
import operator
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "factor-synthesis/scripts"))
from synthesis_core import (
    DIRECTIONS,
    Factor,
    SynthesisError,
    is_a_share,
    iso_date,
    normalize_code,
    rank_ticks,
    synthesize,
)

OPS = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "=": operator.eq,
    "!=": operator.ne,
}


def require(ok, message):
    if not ok:
        raise SynthesisError(message)


def fields(obj, required, optional=()):
    require(
        isinstance(obj, dict) and set(required) <= obj.keys() <= set(required) | set(optional),
        "字段缺失或含未支持字段，请按选股规则模板确认",
    )


def integer(n, low, high):
    return type(n) is int and low <= n <= high


def label(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[\w一-龥][\w .()（）%/·-]{0,79}", value),
        "名称或单位无效，请核对来源",
    )
    return value


def ids(names):
    require(
        isinstance(names, list)
        and 1 <= len(names) <= 10
        and all(isinstance(n, str) and re.fullmatch(r"\w[\w.-]{0,99}", n) for n in names)
        and len({n.casefold() for n in names}) == len(names),
        "每次导出需要 1–10 个不同因子 ID",
    )
    return sorted(names)


def codes(raw):
    require(isinstance(raw, list) and 1 <= len(raw) <= 10000, "股票池需 1–10000 个代码")
    values = [normalize_code(c) for c in raw]
    require(all(map(is_a_share, values)) and len(set(values)) == len(values), "股票代码无效或规范化后重复")
    return sorted(values)


def number(v):
    require(
        isinstance(v, str) and len(v) <= 32 and re.fullmatch(r"-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", v),
        "阈值或权重请用明确的十进制字符串",
    )
    return Fraction(v)


def validate(r):
    fields(r, ["date", "pool", "score", "top"], ["conditions", "minimum", "industry"])
    if r["date"] != "latest":
        iso_date(r["date"])
    require(
        integer(r["top"], 1, 10000) and integer(r.get("minimum", 20), 2, 100000),
        "Top N 需为 1–10000，最低共同样本需为 2–100000",
    )
    pool = r["pool"]
    fields(pool, ["type"], ["name", "codes", "allow_upload"])
    kind = pool["type"]
    require(kind in ("authorized", "custom", "index"), "请明确股票池")
    fields(
        pool,
        {"authorized": ["type"], "custom": ["type", "codes"], "index": ["type", "name"]}[kind],
        ["allow_upload"] if kind == "custom" else [],
    )
    if kind == "custom":
        require(type(pool.get("allow_upload", False)) is bool, "名单上传许可只能明确使用布尔值")
        codes(pool["codes"])
    if kind == "index":
        label(pool["name"])
    require(r.get("industry", "auto") in ("auto", "snapshot", "off", "mcp-sw1", "mcp-zx1"), "行业来源无效")
    rows = r["score"]
    require(isinstance(rows, list) and 1 <= len(rows) <= 10, "打分需要 1–10 个因子")
    weights, names, directions = [], [], []
    for item in rows:
        fields(item, ["id", "direction"], ["weight", "override"])
        names.append(item["id"])
        direction = item.get("override", item["direction"])
        require(
            item["direction"] in DIRECTIONS | {"unspecified"} and direction in DIRECTIONS,
            "因子方向不明确，需确认后覆盖",
        )
        directions.append(direction)
        weights.append(item.get("weight", "1"))
    ids(names)
    require(
        sum("weight" in a for a in rows) in (0, len(rows))
        and all(isinstance(w, str) for w in weights)
        and len({w.endswith("%") for w in weights}) == 1,
        "权重须覆盖所有打分项且不能混用百分比和普通数字",
    )
    raw = [number(w.removesuffix("%")) for w in weights]
    require(all(w >= 0 for w in raw) and sum(raw) > 0, "手工权重必须非负且至少一项为正")
    specs = [
        Factor(a["id"], a["direction"], d, w, w / sum(raw)) for a, d, w in zip(rows, directions, raw) if w
    ]
    conditions = r.get("conditions", [])
    require(isinstance(conditions, list) and len(conditions) <= 30, "最多 30 条交集条件")
    factors = {s.name for s in specs}
    units = {}
    for c in conditions:
        fields(c, ["id", "kind", "op", "value"], ["unit"])
        ids([c["id"]])
        factors.add(c["id"])
        require(c["op"] in OPS and c["kind"] in ("raw", "percentile"), "请明确原值或原始分位及比较符")
        v = number(c["value"])
        if c["kind"] == "raw":
            unit = c.get("unit")
            if unit != "%":
                label(unit)
            require(units.setdefault(c["id"], unit) == unit, "同一因子存在冲突单位，请确认换算后再筛选")
        else:
            require(0 <= v <= 100 and "unit" not in c, "原始分位仅接受 0–100")
    require(len({x.casefold() for x in factors}) == len(factors), "因子大小写冲突")
    return specs, sorted(factors)


def index_codes(snap):
    fields(snap, ["name", "date", "source"], ["codes", "pages"])
    require(("codes" in snap) != ("pages" in snap), "指数快照需完整代码列表或同一版本分页")
    if "codes" in snap:
        return codes(snap["codes"])
    pages = snap["pages"]
    require(isinstance(pages, list) and 1 <= len(pages) <= 10000, "成份分页为空或超限")
    combined = []
    for i, page in enumerate(pages):
        fields(page, ["date", "version", "offset", "next_offset", "total", "codes"])
        label(page["version"])
        require(
            page["date"] == snap["date"]
            and page["version"] == pages[0]["version"]
            and integer(page["total"], 1, 10000)
            and page["total"] == pages[0]["total"]
            and integer(page["offset"], 0, 9999)
            and page["offset"] == len(combined),
            "指数分页日期、版本、总量或偏移不一致，请重新读取",
        )
        combined.extend(codes(page["codes"]))
        next_offset = page["next_offset"]
        require(
            (i + 1 == len(pages) and next_offset is None and len(combined) == page["total"])
            or (
                i + 1 < len(pages)
                and integer(next_offset, 1, 9999)
                and next_offset == len(combined) < page["total"]
            ),
            "指数分页中断或未收齐",
        )
    return codes(combined)


def target_day(r, context, today, factors):
    if r["date"] == "latest":
        history = context.get("availability")
        require(
            isinstance(history, list) and 1 <= len(history) <= 8, "最新模式需提供从上海今天起逐日核查的记录"
        )
        for i, row in enumerate(history):
            fields(row, ["date", "available"])
            day = today - timedelta(days=i)
            require(
                iso_date(row["date"]) == day
                and isinstance(row["available"], list)
                and set(row["available"]) <= set(factors)
                and len(set(row["available"])) == len(row["available"]),
                "共同日期证据不连续或因子不匹配",
            )
            if set(row["available"]) == set(factors):
                require(i == len(history) - 1, "已有较新共同日，不能回退")
                break
        else:
            raise SynthesisError("近 7 天没有已确认共同日，停止并请用户明确固定日期")
    else:
        day = iso_date(r["date"])
        require(day <= today and "availability" not in context, "固定日禁止未来日期或回退记录")
    return day


def resolve(r, context, today):
    specs, factors = validate(r)
    fields(context, [], ["availability", "index", "industry", "mcp_version"])
    day = target_day(r, context, today, factors)
    pool = r["pool"]
    require(("index" in context) == (pool["type"] == "index"), "指数池需提供匹配的有日期成份快照")
    universe = []
    if pool["type"] == "index":
        snap = context["index"]
        universe = index_codes(snap)
        label(snap["source"])
        require(
            pool["name"] == snap["name"] and iso_date(snap["date"]) <= day, "指数名称不匹配或快照晚于选股日"
        )
    elif pool["type"] == "custom":
        universe = codes(pool["codes"])
    if r.get("industry") in ("mcp-sw1", "mcp-zx1"):
        require("mcp_version" in context, "请提供对应版本的 MCP 行业分页")
    require(
        ("industry" in context) == (r.get("industry") in ("snapshot", "mcp-sw1", "mcp-zx1")),
        "行业快照与规则不匹配",
    )
    if "industry" in context:
        snap = context["industry"]
        fields(snap, ["source", "date", "labels"])
        label(snap["source"])
        require(iso_date(snap["date"]) <= day and isinstance(snap["labels"], dict), "行业快照日期或内容错误")
        if snap["labels"]:
            codes(list(snap["labels"]))
        for key, value in snap["labels"].items():
            require(key == normalize_code(key), "行业标签请用规范代码")
            label(value)
    return specs, factors, day, universe


def percentiles(panel, valid, ascending=False):
    if len(valid) < 2:
        return {}
    return {
        k: Fraction(100 * t, 2 * (len(valid) - 1)) for k, t in rank_ticks(panel, valid, ascending).items()
    }


def counts(universe, passed, known):
    return dict(
        before=len(universe),
        missing=len(universe - known),
        failed=len((universe & known) - passed),
        passed=len(universe & passed),
    )


def private_pool(rule):
    pool = rule["pool"]
    return pool["type"] == "custom" and pool.get("allow_upload") is not True


def calculate(r, panels, pool, labels, *, legacy_scope=False):
    specs, names = validate(r)
    require(set(panels) == set(names), "导出未覆盖全部条件和打分因子")
    exported = set().union(*(set(p) for p in panels.values()))
    universe = set(pool) if pool else exported
    if private_pool(r) and not legacy_scope:
        universe &= exported
        # An empty pool otherwise means "all" to the shared synthesis engine.
        panels = {n: {k: v for k, v in panel.items() if k in universe} for n, panel in panels.items()}
    valid = {
        n: {k for k, v in panel.items() if k in universe and v is not None and math.isfinite(v)}
        for n, panel in panels.items()
    }
    core = synthesize({s.name: panels[s.name] for s in specs}, specs, sorted(universe), r.get("minimum", 20))
    common = set.intersection(*(valid[s.name] for s in specs))
    audit = []
    remaining = universe.copy()
    raw_pct = {}
    for c in r.get("conditions", []):
        n = c["id"]
        if c["kind"] == "percentile":
            if n not in raw_pct:
                raw_pct[n] = percentiles(panels[n], valid[n])
            values = raw_pct[n]
        else:
            values = {k: Fraction(str(panels[n][k])) for k in valid[n]}
        known = set(values)
        threshold = number(c["value"])
        passed = {k for k, v in values.items() if OPS[c["op"]](v, threshold)}
        audit.append(
            dict(
                condition=c,
                denominator=len(valid[n]),
                independent=counts(universe, passed, known),
                step=counts(remaining, passed, known),
            )
        )
        remaining &= passed
    result = dict(
        universe=len(universe),
        valid={k: len(v) for k, v in valid.items()},
        conditions=audit,
        common=len(common),
        minimum=core["minimum"],
        constants=core["constant_factors"],
        filtered=len(remaining),
        missing_score=len(remaining - common),
        eligible=len(remaining & common),
        weights={s.name: str(s.weight) for s in specs},
        directions={s.name: s.direction for s in specs},
        top=r["top"],
        remaining_slots=r["top"],
        candidates=[],
        boundary=[],
        concentration={},
        status="no_result",
        reason=None,
    )
    if core["status"] != "success" or not remaining & common:
        result["reason"] = "共同有效池不足" if core["status"] != "success" else "没有同时达标且可打分的股票"
        return result
    points = {s.name: percentiles(panels[s.name], common, s.direction == "ascending") for s in specs}
    totals = {k: sum(points[s.name][k] * s.weight for s in specs) for k in remaining & common}
    ordered = sorted(totals, key=lambda k: (-totals[k], k))
    cutoff = totals[ordered[min(len(ordered), r["top"]) - 1]]
    split = len(ordered) > r["top"] and totals[ordered[r["top"]]] == cutoff
    for index, k in enumerate(ordered):
        if index >= r["top"] and totals[k] != cutoff:
            break
        if index == 0 or totals[k] != totals[ordered[index - 1]]:
            rank = index + 1
        row = dict(
            code=k,
            score=float(totals[k]),
            exact=str(totals[k]),
            industry=labels.get(k, "未知"),
            rank=rank,
            position=rank,
            boundary=split and totals[k] == cutoff,
            contributions={
                s.name: dict(
                    value=panels[s.name][k],
                    points=float(points[s.name][k]),
                    contribution=float(points[s.name][k] * s.weight),
                    denominator=len(common),
                )
                for s in specs
            },
            conditions=[
                dict(
                    value=panels[c["id"]][k],
                    percentile=float(raw_pct[c["id"]][k]) if c["kind"] == "percentile" else None,
                )
                for c in r.get("conditions", [])
            ],
        )
        if row["boundary"]:
            result["boundary"].append(row)
        else:
            result["candidates"].append(row)
    for row in result["candidates"]:
        name = row["industry"]
        result["concentration"][name] = result["concentration"].get(name, 0) + 1
    result["remaining_slots"] = r["top"] - len(result["candidates"])
    result["status"] = "partial_success" if result["remaining_slots"] else "success"
    if split:
        result["reason"] = "跨界同分组全部待定，未按代码补足。"
    return result
