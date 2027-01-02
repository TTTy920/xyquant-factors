"""同一报告期、同一生效版本的权益基准合成。调用方负责选期和选版本。

所有输出权重均以 1 表示 100%。仅依赖标准库，不读写文件。
"""

from collections import defaultdict
from collections.abc import Mapping
from math import fsum, isfinite
import re

_TOL = 0.001  # 0.10 个百分点
_EPS = 1e-12
_UNKNOWN = "未分类"


def _code(raw):
    if not isinstance(raw, str) or raw.strip().upper() in {"", "NAN", "NONE", "NULL", "<NA>", "-", "--", "N/A"}:
        raise ValueError(f"代码无效 {raw!r}")
    code = raw.strip().upper()
    # Preserve the historical identifier. 20!2.HK and 20.HK are distinct.
    match = re.fullmatch(r"([0-9]+)(![0-9]+)?\.HK", code)
    if match:
        if len(match[1]) > 5 or int(match[1]) == 0:
            raise ValueError(f"港股代码无效 {code}")
        return f"{match[1].zfill(5)}{match[2] or ''}.HK"
    return code


def _weight(raw, limit):
    try:
        value = float(raw)
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"无效权重 {raw!r}") from None
    if isinstance(raw, bool) or not isfinite(value) or not 0 <= value <= limit:
        raise ValueError(f"权重越界或非有限数 {raw!r}")
    return value


def _components(components, unit):
    merged = defaultdict(float)
    small = large = False
    for index, raw in components:
        weight = _weight(raw, 100)
        if weight == 0:
            continue
        merged[_code(index)] += weight
        small |= weight <= 1
        large |= weight > 1
    if unit == "auto" and small and large:
        raise ValueError("权益原比例可能混用单位，请核实并指定 component_unit")
    scale = 100 if unit == "percent" or (unit == "auto" and large) else 1
    total = fsum(merged.values())
    if not 0 < total <= scale + _EPS:
        raise ValueError("权益原比例合计须为正且不得超过 100%，请检查单位")
    return {index: value / total for index, value in merged.items()}


def _snapshot(rows, unit, index, warnings):
    values = {}
    blanks = 0
    for security, raw in rows:
        code = _code(security)
        if code in values:
            raise ValueError(f"单指数内证券重复 {code}")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            values[code] = 0.0
            blanks += 1
        else:
            values[code] = _weight(raw, 100)
    total = fsum(values.values())
    scale = 100 if unit == "percent" or (unit == "auto" and total > 1 + _TOL + _EPS) else 1
    if blanks:
        warnings.append(f"{index} 有 {blanks} 条空权重，仅使用已披露数值，原合计 {total:.10g}")
    if abs(total / scale - 1) > _TOL + _EPS or max(values.values(), default=0) > scale:
        raise ValueError(f"成分权重原合计 {total:.10g}，单位或权重异常")
    # 空权重不能用其他股票补齐。对无空值的合格快照仅消除舍入误差。
    denominator = scale if blanks else total
    return {code: w / denominator for code, w in values.items() if w > 0}


def combine(components, snapshots, *, component_unit="auto", snapshot_unit="auto"):
    """按权益原比例合成。components 为 (指数代码, 原比例) 序列。

    snapshots 将指数代码映射到 (证券代码, 权重) 序列。两类单位可指定
    percent、fraction 或 auto。自动时原比例须同量纲，快照逐指数判定。
    coverage 统计通过校验的指数所占权益比例。失败指数不参与再分配。
    """
    units = ("auto", "percent", "fraction")
    if component_unit not in units or snapshot_unit not in units:
        raise ValueError("单位须为 auto、percent 或 fraction")
    if not isinstance(snapshots, Mapping):
        raise ValueError("snapshots 须为指数代码到成分序列的映射")
    ratios = _components(components, component_unit)
    sources = {}
    for key, rows in snapshots.items():
        index = _code(key)
        if index in sources:
            raise ValueError(f"同一指数有多份快照 {index}")
        sources[index] = rows
    weights = defaultdict(float)
    missing, warnings = [], []
    for index, ratio in ratios.items():
        rows = sources.get(index)
        try:
            if rows is None:
                raise ValueError("缺少快照")
            stocks = _snapshot(rows, snapshot_unit, index, warnings)
        except (ValueError, TypeError) as exc:
            missing.append(index)
            warnings.append(f"{index} 未纳入，{exc}")
            continue
        for code, weight in stocks.items():
            weights[code] += ratio * weight
    return {
        "status": "incomplete" if missing else "complete",
        "coverage": fsum(w for i, w in ratios.items() if i not in missing) if missing else 1.0,
        "weights": dict(weights),
        "missing": missing,
        "component_weights": ratios,
        "warnings": warnings,
    }


def industry_weights(weights, industry_map):
    """按行业合计 0–1 口径持股权重，保留未分类和部分组合的原始规模。"""
    labels, seen, result = {}, set(), defaultdict(float)
    for raw, label in industry_map.items():
        code = _code(raw)
        name = label.strip() if isinstance(label, str) else ""
        if name.lower() in {"", "0", "0.0", "-", "--", "na", "n/a", "none", "null", "<na>", "nan"}:
            name = _UNKNOWN
        if code in labels and labels[code] != name:
            raise ValueError(f"行业分类冲突 {code}")
        labels[code] = name
    for raw, value in weights.items():
        code = _code(raw)
        if code in seen:
            raise ValueError(f"持股代码重复 {code}")
        seen.add(code)
        weight = _weight(value, 1)
        if weight:
            result[labels.get(code, _UNKNOWN)] += weight
    if fsum(result.values()) > 1 + _TOL + _EPS:
        raise ValueError("持股合计超过 100% 容差")
    return dict(result)


def active_weights(fund_weights, basket, industry_map):
    """按行业返回基金股票组合减基准的权重差。0.01 表示超配 1 个百分点。"""
    if (basket.get("status") != "complete" or basket.get("coverage") != 1
            or basket.get("missing")):
        raise ValueError("基准不完整，不能比较超低配")
    fund = industry_weights(fund_weights, industry_map)
    benchmark = industry_weights(basket["weights"], industry_map)
    for name, values in (("基金", fund), ("基准", benchmark)):
        if abs(fsum(values.values()) - 1) > _TOL + _EPS:
            raise ValueError(f"{name}股票组合不完整或单位错误")
        values.pop(_UNKNOWN, None)
        retained = fsum(values.values())
        if retained <= _EPS:
            raise ValueError(f"{name}无可归类的正权重股票")
        for sector in values:
            values[sector] /= retained
    return {key: fund.get(key, 0.0) - benchmark.get(key, 0.0)
            for key in sorted(fund.keys() | benchmark.keys())}
