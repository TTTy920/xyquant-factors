"""Raw disclosures and SW1 weights, normalized only on complete classified portfolios."""

from collections import defaultdict
from math import fsum, isfinite

import pandas as pd

from fund_data import DataError, security_key


UNKNOWN = "未分类"
SUM_TOLERANCE_PP = 0.10
EPSILON = 1e-9


def _number(value):
    if value is None or pd.isna(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def _name(value):
    if value is None or pd.isna(value):
        return None
    return str(value).strip() or None


def _sector(value):
    label = _name(value)
    return UNKNOWN if not label or label.casefold() in {
        "0", "0.0", "-", "--", "na", "n/a", "none", "null", "<na>", "nan"
    } else label


def _industries(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[row["sector"]].append(row[key])
    return {sector: (fsum(weights), len(weights)) for sector, weights in groups.items()}


def _classified(rows, key, normalize=True):
    """New rows for analytics. Never alter NAV weights, stock ranks or original disclosures."""
    known = [r for r in rows if r["sector"] != UNKNOWN]
    total = fsum(r[key] for r in known)
    if total <= EPSILON:
        return [], total
    if not normalize:
        return known, total
    return [{**r, key: 100.0*r[key]/total} for r in known], total


def profile(holding, classification, names=None):
    """Describe the fund's original disclosed weights and same-period sectors."""
    labels = classification["labels"] if classification else {}
    names = names or {}
    rows = []
    for record in holding["rows"].itertuples(index=False):
        code = security_key(record.code)
        if not code:
            raise DataError("持仓含无效的证券代码。")
        weight = _number(record.fund_pct)
        if weight is None or weight < 0:
            raise DataError(f"持仓权重缺失或无效：{code}")
        rows.append({
            "code": code,
            "original_code": str(record.original_code),
            "name": _name(names.get(code)),
            "sector": _sector(labels.get(code)),
            "fund_pct": weight,
            "nav_pct": _number(record.nav_pct),
            "quantity": _number(record.quantity),
            "market_value": _number(record.market_value),
            "rank": _number(record.rank),
        })
    if len({row["code"] for row in rows}) != len(rows):
        raise DataError("持仓中存在重复证券代码，无法计算行业配置")
    # Keep the disclosure order available, and rank concentration by weight.
    rows.sort(key=lambda row: (row["rank"] is None, row["rank"] or 0, -row["fund_pct"], row["code"]))
    top = sorted(rows, key=lambda row: (-row["fund_pct"], row["code"]))[:10]
    total = fsum(row["fund_pct"] for row in rows)
    full = holding["scope"] == "full"
    valid = (abs(total - 100.0) <= SUM_TOLERANCE_PP + EPSILON if full
             else 0 < total <= 100.0 + SUM_TOLERANCE_PP + EPSILON)
    classified, retained = _classified(rows, "fund_pct", full)
    skipped = [r for r in rows if r["sector"] == UNKNOWN]
    status, reason = "ok", None
    if not valid:
        status, reason = "invalid_holdings", f"披露持仓权重合计为 {total:.6g}%，请核实完整性。"
    elif not classified:
        status, reason = "classification_missing", "本期无可归类的正权重股票，无法计算行业分布。"
    industries = _industries(classified, "fund_pct") if status == "ok" else {}
    industry_rows = [
        {"sector": sector, "fund_pct": weight, "stock_count": count}
        for sector, (weight, count) in industries.items()
    ]
    industry_rows.sort(key=lambda row: (row["sector"] == UNKNOWN, -row["fund_pct"], row["sector"]))
    nav_weights = [row["nav_pct"] for row in rows]
    return {
        "status": status, "reason": reason,
        "industry_basis": "classified_normalized" if full else "disclosed_of_all_stocks",
        "classified_pct": retained,
        "unclassified_count": len(skipped),
        "period": holding["period"],
        "release_date": holding.get("release_date"),
        "scope": holding["scope"],
        "classification_date": classification.get("date") if classification else None,
        "stock_position_pct": _number(holding.get("stock_position_pct")),
        "stock_count": len(rows),
        "weight_sum_pct": total,
        "nav_weight_sum_pct": fsum(nav_weights) if rows and None not in nav_weights else None,
        "unclassified_pct": fsum(row["fund_pct"] for row in skipped),
        "industries": industry_rows,
        "holdings": rows,
        "top_holdings": top,
        "concentration": {
            "cr5_pct": fsum(row["fund_pct"] for row in top[:5]),
            "cr10_pct": fsum(row["fund_pct"] for row in top),
        },
    }


def _benchmark(index_rows, labels):
    rows = []
    seen = set()
    periods = set()
    indices = set()
    for record in index_rows:
        code = security_key(record.get("wind_code"))
        weight = _number(record.get("i_weight"))
        if not code or weight is None or weight < 0 or code in seen:
            raise DataError("基准成分代码或权重缺失、无效或重复")
        seen.add(code)
        if record.get("date"):
            periods.add(str(record["date"]))
        if record.get("index"):
            indices.add(str(record["index"]).strip().upper())
        rows.append({
            "code": code,
            "name": _name(record.get("sec_name")),
            "sector": _sector(labels.get(code)),
            "index_pct": weight,
        })

    total = fsum(row["index_pct"] for row in rows)
    if abs(total - 100.0) > SUM_TOLERANCE_PP + EPSILON:
        raise DataError(f"基准权重合计为 {total:.6g}%，需要核对成分覆盖后再计算超低配")
    if len(periods) > 1 or len(indices) > 1:
        raise DataError("基准记录包含多个快照日期或指数代码")
    # The component-coverage and total-weight checks precede any SW1 exclusions.
    preserve = any(r.get("has_nulls", False) for r in index_rows)
    missing = max(0.0, 100.0-total) if preserve else 0.0
    unclassified = fsum(r["index_pct"] for r in rows if r["sector"] == UNKNOWN)
    classified, retained = _classified(rows, "index_pct")
    if not classified:
        raise DataError("权益基准无可归类的正权重证券，无法计算行业偏离。")
    grouped = _industries(classified, "index_pct")
    summary = {
        "index": next(iter(indices), None),
        "period": next(iter(periods), None),
        "stock_count": len(rows),
        "raw_weight_pct": total,
        "normalized_weight_pct": fsum(row["index_pct"] for row in classified),
        "industry_basis": "classified_normalized",
        "classified_pct": retained,
        "unclassified_count": len(rows)-len(classified),
        "unclassified_pct": unclassified,
        "unclassified_label_pct": unclassified,
        "missing_weight_pct": missing,
        "has_nulls": preserve,
    }
    return classified, grouped, summary


def _direction(lower, upper):
    if lower > EPSILON:
        return "超配"
    if upper < -EPSILON:
        return "低配"
    if max(abs(lower), abs(upper)) <= EPSILON:
        return "持平"
    return "待确认"


def _upper(weight, allowance):
    return max(weight, min(100.0, weight + allowance))


def _sector_comparison(fund_groups, benchmark_groups, fund_allowance, benchmark_allowance):
    rows = []
    for sector in fund_groups.keys() | benchmark_groups.keys():
        fund_pct, fund_count = fund_groups.get(sector, (0.0, 0))
        index_pct, index_count = benchmark_groups.get(sector, (0.0, 0))
        display = {
            "sector": sector,
            "fund_pct": fund_pct,
            "index_pct": index_pct,
            "fund_stock_count": fund_count,
            "index_stock_count": index_count,
        }
        if sector == UNKNOWN:
            rows.append({**display, "fund_lower_pct": None, "fund_upper_pct": None,
                         "index_lower_pct": None, "index_upper_pct": None,
                         "gap_pp": None, "gap_lower_pp": None, "gap_upper_pp": None,
                         "direction": UNKNOWN})
            continue
        fund_upper = _upper(fund_pct, fund_allowance)
        index_upper = _upper(index_pct, benchmark_allowance)
        lower = fund_pct - index_upper
        upper = fund_upper - index_pct
        rows.append({**display, "fund_lower_pct": fund_pct, "fund_upper_pct": fund_upper,
                     "index_lower_pct": index_pct, "index_upper_pct": index_upper,
                     "gap_pp": fund_pct-index_pct, "gap_lower_pp": lower,
                     "gap_upper_pp": upper, "direction": _direction(lower, upper)})
    rows.sort(key=lambda row: (row["gap_pp"] is None, -abs(row["gap_pp"] or 0), row["sector"]))
    return rows


def _stock_contributors(fund_rows, index_rows):
    fund = {row["code"]: row for row in fund_rows}
    index = {row["code"]: row for row in index_rows}
    by_industry = defaultdict(list)
    for code in fund.keys() | index.keys():
        stock = fund.get(code, {})
        member = index.get(code, {})
        sector = stock.get("sector") or member["sector"]
        if sector == UNKNOWN:
            continue
        fund_pct = stock.get("fund_pct", 0.0)
        index_pct = member.get("index_pct", 0.0)
        if abs(fund_pct - index_pct) > EPSILON:
            by_industry[sector].append({
                "code": code, "name": stock.get("name") or member.get("name"),
                "fund_pct": fund_pct, "index_pct": index_pct, "gap_pp": fund_pct-index_pct,
            })
    result = {}
    for sector, rows in sorted(by_industry.items()):
        rows.sort(key=lambda row: (-abs(row["gap_pp"]), row["code"]))
        result[sector] = rows[:10]
    return result


def compare(holding, classification, index_rows, names=None):
    """Normalize classified portfolios independently. Bounds apply only to heavy holdings."""
    fund = profile(holding, classification, names)
    result = {"status": "unavailable", "fund": fund, "benchmark": None,
              "industries": [], "stock_contributors": {}}
    if fund["status"] != "ok":
        return {**result, "status":fund["status"], "reason":fund["reason"]}
    if not index_rows:
        return {**result, "reason": "选择的基准没有可用的同期成分权重"}

    total = fund["weight_sum_pct"]
    try:
        index, index_groups, benchmark = _benchmark(index_rows, classification["labels"])
    except DataError as error:
        return {**result, "reason": str(error)}

    heavy = fund["scope"] == "heavy"
    classified, _ = _classified(fund["holdings"], "fund_pct", not heavy)
    fund_groups = _industries(classified, "fund_pct")
    # Every classified sector in the same-month universe must be represented,
    # including sectors absent on both sides. Never import future labels.
    for label in set(classification["labels"].values()):
        sector = _sector(label)
        if sector != UNKNOWN:
            fund_groups.setdefault(sector, (0.0, 0))
    undisclosed = max(0.0, 100.0 - total) if fund["scope"] == "heavy" else 0.0
    residual = max(0.0, 100.0-total) if fund["scope"] == "full" and total < 100.0-EPSILON else 0.0
    fund_allowance = fund["unclassified_pct"] + undisclosed if heavy else 0.0
    industries = _sector_comparison(fund_groups, index_groups, fund_allowance, 0.0)
    contributors, note = {}, None
    if fund["scope"] == "heavy":
        # A partial disclosure supports bounds, not a point estimate or a
        # negative contribution for every stock missing from the top list.
        for row in industries:
            row["gap_pp"] = None
        note = "季报仅据已披露重仓判断可确认的偏离方向和最低幅度。"
    elif benchmark["has_nulls"]:
        note = "基准含空权重，暂不列示精确个股贡献。"
    else:
        contributors = _stock_contributors(classified, index)
    return {"status": "ok", "fund": fund, "benchmark": benchmark,
            "fund_undisclosed_pct": undisclosed, "fund_uncertain_pct": fund_allowance,
            "fund_residual_pct": residual, "industries": industries,
            "stock_contributors": contributors, "stock_contributors_note": note}


def _period_summary(comparison):
    original = comparison["fund"]
    return {"fund": {key: original[key] for key in ("period", "release_date", "scope",
            "classification_date", "stock_count", "weight_sum_pct", "unclassified_pct",
            "unclassified_count", "classified_pct", "industry_basis")},
            "benchmark": comparison["benchmark"]}


def _zero_industry(comparison):
    lower = upper = 0.0
    return {"fund_pct": 0.0, "index_pct": 0.0, "gap_pp": 0.0,
            "gap_lower_pp": lower, "gap_upper_pp": upper, "direction": _direction(lower, upper)}


def changes(before_comparison, after_comparison):
    """Decompose relative under/overweight changes across complete disclosures."""
    result = {"status": "unavailable", "industries": [],
              "before": _period_summary(before_comparison),
              "after": _period_summary(after_comparison)}
    before, after = before_comparison, after_comparison
    if before["status"] != "ok" or after["status"] != "ok":
        return {**result, "reason": "至少一期缺少可比的基金或基准配置"}
    if before["fund"]["scope"] != "full" or after["fund"]["scope"] != "full":
        return {**result, "reason": "跨期超低配变化需要两期完整持仓"}
    if before["fund"]["period"] >= after["fund"]["period"]:
        return {**result, "reason": "跨期比较的基期应早于本期"}
    if before["benchmark"]["index"] != after["benchmark"]["index"]:
        return {**result, "reason": "两期需要使用同一比较基准"}

    starting = {row["sector"]: row for row in before["industries"] if row["sector"] != UNKNOWN}
    ending = {row["sector"]: row for row in after["industries"] if row["sector"] != UNKNOWN}
    before_zero, after_zero = _zero_industry(before), _zero_industry(after)
    rows = []
    for sector in starting.keys() | ending.keys():
        a = starting.get(sector, before_zero)
        b = ending.get(sector, after_zero)
        fund_change = b["fund_pct"]-a["fund_pct"]
        index_change = b["index_pct"]-a["index_pct"]
        lower = b["gap_lower_pp"] - a["gap_upper_pp"]
        upper = b["gap_upper_pp"] - a["gap_lower_pp"]
        direction = _direction(lower, upper)
        rows.append({"sector": sector, "before_fund_pct": a["fund_pct"], "after_fund_pct": b["fund_pct"],
                     "before_index_pct": a["index_pct"], "after_index_pct": b["index_pct"],
                     "before_gap_pp": a["gap_pp"], "after_gap_pp": b["gap_pp"],
                     "before_direction": a.get("direction"), "after_direction": b.get("direction"),
                     "before_gap_lower_pp": a["gap_lower_pp"], "before_gap_upper_pp": a["gap_upper_pp"],
                     "after_gap_lower_pp": b["gap_lower_pp"], "after_gap_upper_pp": b["gap_upper_pp"],
                     "fund_change_pp": fund_change, "index_change_pp": index_change,
                     "gap_change_pp": fund_change-index_change,
                     "gap_change_lower_pp": lower, "gap_change_upper_pp": upper,
                     "gap_change_direction": {"超配": "上升", "低配": "下降"}.get(direction, direction)})
    rows.sort(key=lambda row: (-abs(row["gap_change_pp"]), row["sector"]))
    return {**result, "status": "ok", "industries": rows}
