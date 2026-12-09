"""Deterministic long-only rotation backtests using one workbook's prices.

No database, network, notebook execution, or original-score reconstruction.
"""
from __future__ import annotations

import math
import re
from fractions import Fraction
from typing import Any

import numpy as np
import pandas as pd

from rotation_evaluation import evaluate_result
from rotation_universe import normalize_universe, universe_label as get_universe_label


COMPREHENSIVE = "801230.SI"
BUILTIN_FIELDS = ["综合排名", "技术面排名", "基本面排名", "资金流排名", "宏观效应排名",
                  "内生动量排名", "动量溢出排名", "领先个股动量排名", "真实业绩排名",
                  "分析师预测排名", "窄基ETF资金流排名", "机构资金流向排名"]


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期必须包含年份，格式为 YYYY-MM-DD。")
    return pd.Timestamp(value)


def _iso(value):
    return pd.Timestamp(value).strftime("%Y-%m-%d")


def _finite_number(value, name, minimum=0):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name}必须为不小于{minimum}的有限数值。")
    return float(value)


def _metrics(values, baseline=1.0, count_initial=True):
    values = np.asarray(values, dtype=float)
    if not len(values) or not np.isfinite(values).all() or (values <= 0).any() or baseline <= 0:
        raise ValueError("净值含缺失、非有限数或非正数。")
    normalized = np.r_[1., values / baseline]
    returns = normalized[1:] / normalized[:-1] - 1
    if not count_initial:
        returns = returns[1:]
    n = len(returns)
    total = float(normalized[-1] - 1)
    return {
        "total_return": total,
        "annualized_return_252": float((1 + total) ** (252 / n) - 1) if n else None,
        "annualized_volatility_252": float(np.std(returns, ddof=1) * np.sqrt(252)) if n > 1 else None,
        "max_drawdown": float(1 - np.min(normalized / np.maximum.accumulate(normalized))),
        "return_observations": n,
        "positive_day_ratio": float(np.mean(returns > 0)) if n else None,
        "units": "小数比例；年化252交易日；区间回撤以区间基点重新计算",
    }


def _settings(config):
    if not isinstance(config, dict):
        raise ValueError("模型配置必须是JSON对象。")
    allowed = {"mode", "start", "end", "factors", "top_n", "allocation", "rebalance",
               "missing_policy", "fee_bps", "include_comprehensive", "max_signal_age_days", "name", "industries", "group_selection", "universe"}
    unknown = set(config) - allowed
    if unknown:
        raise ValueError("未知配置字段：" + ", ".join(sorted(unknown)))
    c = dict(config)
    c.setdefault("mode", "custom")
    if c["mode"] == "original":  # Compatibility for previously saved configurations.
        c["mode"] = "workbook"
    if c["mode"] not in {"workbook", "custom"}:
        raise ValueError("mode只能是workbook或custom。")
    start, end = _date(c.get("start")), _date(c.get("end"))
    if start > end:
        raise ValueError("开始日期晚于结束日期。")
    c["fee_bps"] = _finite_number(c.get("fee_bps", 0), "fee_bps")
    if c["fee_bps"] >= 10000:
        raise ValueError("fee_bps必须小于10000，按成交金额单边收费。")
    if c["mode"] == "workbook":
        forbidden = set(c) & {"factors", "top_n", "allocation", "rebalance", "missing_policy", "include_comprehensive", "max_signal_age_days", "industries", "group_selection"}
        if forbidden or c["fee_bps"]:
            raise ValueError("workbook按工作簿复现行业轮动策略持仓，只接受start/end/name/universe和零费率；更改规则请用custom。")
        return c, start, end
    factors = c.get("factors")
    if not isinstance(factors, list) or not factors:
        raise ValueError("custom必须提供非空factors列表。")
    seen = set()
    normalized = []
    for f in factors:
        if not isinstance(f, dict) or set(f) - {"source", "field", "direction", "weight"}:
            raise ValueError("因子配置仅支持source、field、direction、weight。")
        if f.get("source") not in {"builtin", "client"} or not isinstance(f.get("field"), str) or not f["field"]:
            raise ValueError("每个因子必须指定builtin/client来源和field。")
        if f.get("direction") not in {"higher", "lower"}:
            raise ValueError("必须先确认因子方向：higher越大越好，lower越小越好。")
        if f["source"] == "builtin" and f["field"] not in BUILTIN_FIELDS:
            raise ValueError("内置仅支持工作簿已导出的排名字段：" + f["field"])
        weight = _finite_number(f.get("weight"), "factor weight")
        if weight <= 0:
            raise ValueError("因子权重必须大于0；不用的因子应从列表移除。")
        key = (f["source"], f["field"])
        if key in seen:
            raise ValueError("重复因子：" + str(key))
        seen.add(key)
        normalized.append(dict(f, weight=weight))
    total = sum(f["weight"] for f in normalized)
    c["factors"] = [dict(f, weight=f["weight"] / total) for f in normalized]
    n = None
    if "group_selection" in c:
        group = c["group_selection"]
        if not isinstance(group, dict) or set(group) != {"groups", "group"}:
            raise ValueError("group_selection必须且只能指定groups和group。")
        count, number = group["groups"], group["group"]
        if (isinstance(count, bool) or not isinstance(count, int) or count < 2 or
                isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= count):
            raise ValueError("分组数groups必须是至少2的整数，group必须是1至groups的整数。")
        if "top_n" in c:
            raise ValueError("group_selection不能同时指定top_n；每组数量由当期行业数均分决定。")
        c["group_selection"] = dict(group)
    else:
        n = c.get("top_n", 6)
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise ValueError("top_n必须为正整数。")
        c["top_n"] = n
    allocation = c.get("allocation", {"method": "equal"})
    if not isinstance(allocation, dict) or set(allocation) - {"method", "weights"}:
        raise ValueError("allocation仅支持method和weights。")
    if allocation.get("method") not in {"equal", "rank_weights"}:
        raise ValueError("allocation.method只能是equal或rank_weights。")
    if "group_selection" in c and allocation["method"] != "equal":
        raise ValueError("分组组合仅支持组内等权allocation.method=equal。")
    if allocation["method"] == "rank_weights":
        weights = allocation.get("weights")
        if not isinstance(weights, list) or len(weights) != n:
            raise ValueError("排序持仓权重的个数必须等于top_n。")
        weights = [_finite_number(w, "portfolio weight") for w in weights]
        if any(w <= 0 for w in weights) or abs(sum(weights) - 1) > 1e-8:
            raise ValueError("持仓权重须全为正数且合计为1，例如[0.8,0.1,0.1]。")
        c["allocation"] = {"method": "rank_weights", "weights": weights}
    else:
        if "weights" in allocation:
            raise ValueError("equal模式不能同时指定weights。")
        c["allocation"] = {"method": "equal"}
    c.setdefault("rebalance", "workbook")
    if c["rebalance"] not in {"workbook", "weekly", "monthly", "daily", "signal_dates"}:
        raise ValueError("不支持的调仓频率。")
    c.setdefault("missing_policy", "error")
    if c["missing_policy"] not in {"error", "drop_industry", "available"}:
        raise ValueError("缺失处理仅支持error、drop_industry、available。")
    c.setdefault("include_comprehensive", False)
    if not isinstance(c["include_comprehensive"], bool):
        raise ValueError("include_comprehensive必须为布尔值。")
    if "industries" in c:
        pool = c["industries"]
        if not isinstance(pool, list) or not pool or any(not isinstance(x, str) or not x for x in pool) or len(set(pool)) != len(pool):
            raise ValueError("industries必须是非空且不重复的行业代码列表。")
        if c.get("universe", "sw_l1") == "sw_l1" and COMPREHENSIVE in pool and not c["include_comprehensive"]:
            raise ValueError("industries包含综合，须明确include_comprehensive=true。")
    if c.get("max_signal_age_days") is not None:
        age = c["max_signal_age_days"]
        if isinstance(age, bool) or not isinstance(age, int) or age < 0:
            raise ValueError("max_signal_age_days必须为非负整数。")
    return c, start, end


def _client_frame(frame):
    required = {"date", "available_date", "industry", "factor", "value"}
    if frame is None or not required.issubset(frame.columns):
        raise ValueError("用户数据需要date、available_date、industry、factor、value；先确认信号可用日期。")
    frame = frame.copy()
    for col in ["date", "available_date"]:
        frame[col] = pd.to_datetime(frame[col], errors="raise")
        if frame[col].isna().any() or any(t != t.normalize() for t in frame[col]):
            raise ValueError("用户日期不能为空或含时分秒；请明确转换成交易日收盘可用日期。")
    if (frame["available_date"] < frame["date"]).any():
        raise ValueError("available_date不能早于数据观测date。")
    if frame[["industry", "factor"]].isna().any().any():
        raise ValueError("用户industry/factor不能为空。")
    if frame.duplicated(["factor", "date", "industry"]).any():
        raise ValueError("用户数据存在重复因子/观测日期/行业；请先明确修订记录处理。")
    # A snapshot is published as a unit. Staggered partial releases need explicit snapshots.
    if frame.groupby(["factor", "date"])["available_date"].nunique().gt(1).any():
        raise ValueError("同一因子截面包含不同available_date；请先拆成完整可用快照，禁止混用未来截面。")
    frame["value"] = pd.to_numeric(frame["value"], errors="raise")
    finite = frame["value"].dropna()
    if not np.isfinite(finite).all():
        raise ValueError("用户因子含无穷值。")
    return frame


def _snapshots(data, factors, client):
    result = {}
    for f in factors:
        key = f["source"] + ":" + f["field"]
        snapshots = []
        if f["source"] == "builtin":
            if f["field"] not in data.signals:
                raise ValueError("工作簿没有字段：" + f["field"])
            for day, group in data.signals.groupby("调仓日期", sort=True):
                vals = pd.to_numeric(group.set_index("行业代码")[f["field"]], errors="raise")
                rows = group.set_index("行业代码")["来源行号"].to_dict() if "来源行号" in group else {}
                snapshots.append({"date": pd.Timestamp(day), "available": pd.Timestamp(day), "values": vals, "rows": rows})
        else:
            group = client[client["factor"] == f["field"]]
            if group.empty:
                raise ValueError("用户数据没有因子：" + f["field"])
            for (day, avail), g in group.groupby(["date", "available_date"], sort=True):
                rows = g.set_index("industry")["source_row"].to_dict() if "source_row" in g else {}
                snapshots.append({"date": pd.Timestamp(day), "available": pd.Timestamp(avail), "values": g.set_index("industry")["value"], "rows": rows})
        result[key] = sorted(snapshots, key=lambda s: (s["available"], s["date"]))
    return result


def _schedule(data, c, snapshots):
    calendar = data.prices.index
    notes = {}
    if c["rebalance"] == "workbook":
        days = pd.DatetimeIndex(sorted(data.signals["调仓日期"].unique()))
    elif c["rebalance"] == "daily":
        days = calendar
    elif c["rebalance"] in {"weekly", "monthly"}:
        period = "W-FRI" if c["rebalance"] == "weekly" else "M"
        # Use the complete supplied calendar, not a requested-window truncated calendar.
        days = pd.DatetimeIndex(pd.Series(calendar, index=calendar).groupby(calendar.to_period(period)).max())
        end_of_period = calendar[-1].to_period(period).end_time.normalize()
        last_weekday = pd.offsets.BusinessDay().rollback(end_of_period)
        if calendar[-1] < last_weekday:
            notes["unconfirmed_terminal_rebalance"] = {
                "last_visible_date": _iso(calendar[-1]), "nominal_last_weekday": _iso(last_weekday),
                "action": "跳过未确认结束的末期；没有外部交易日历，不能将文件尾部误当周/月末，也不能推断节假日。",
            }
            days = days[days != calendar[-1]]
    else:
        dates = sorted({s["available"] for ss in snapshots.values() for s in ss})
        days = pd.DatetimeIndex(sorted({calendar[calendar.searchsorted(d)] for d in dates if calendar.searchsorted(d) < len(calendar)}))
    days = days[(days >= calendar.min()) & (days <= calendar.max())]
    if not days.isin(calendar).all():
        raise ValueError("调仓日期不在工作簿行情交易日历内。")
    return days, notes


def _custom_targets(data, c, start, end, client, exact_weights):
    snapshots = _snapshots(data, c["factors"], client)
    first_available = []
    for ss in snapshots.values():
        valid = [s["available"] for s in ss if s["values"].notna().any()]
        if not valid:
            raise ValueError("所选因子没有任何可用数据。")
        first_available.append(min(valid))
    first = min(first_available) if c["missing_policy"] == "available" else max(first_available)
    schedule, schedule_notes = _schedule(data, c, snapshots)
    schedule = schedule[(schedule >= first) & (schedule <= end)]
    requested_days = data.prices.index[(data.prices.index >= start) & (data.prices.index <= end)]
    if not len(requested_days):
        raise ValueError("请求期间没有交易日。")
    first_return = requested_days[0]
    preceding = schedule[schedule < first_return]
    if len(preceding):
        warmup = preceding[-1]
    elif first_return in schedule:
        warmup = first_return
    else:
        label = _iso(schedule[0]) if len(schedule) else "无"
        raise ValueError(f"请求起点早于模型首个可执行信号{label}；不能用未来信号回填。")
    # A rebalance resets the portfolio, so only its subsequent drift is needed.
    # Earlier incomplete factor history is unrelated to this reporting window.
    schedule = schedule[schedule >= warmup]
    targets, records, diagnostics = {}, [], {"ranking_version": "exact-weighted-ranks-v1", "cutoff_ties": [], "partial_factor_dates": [], "dropped_industries": [], "candidate_pools": [], **schedule_notes}
    diagnostics["exact_factor_weights"] = {key: str(weight) for key, weight in exact_weights.items()}
    group = c.get("group_selection")
    if group:
        diagnostics.update(group_sizes=[], group_boundary_ties=[])
    pointers = {key: -1 for key in snapshots}
    for day in schedule:
        current, all_codes = {}, set()
        for key, ss in snapshots.items():
            pos = pointers[key]
            while pos + 1 < len(ss) and ss[pos + 1]["available"] <= day:
                pos += 1
            pointers[key] = pos
            snap = ss[pos] if pos >= 0 else None
            if snap is not None and c.get("max_signal_age_days") is not None and (day - snap["available"]).days > c["max_signal_age_days"]:
                snap = None
            current[key] = snap
            if snap is not None:
                all_codes.update(snap["values"].index)
        if "industries" in c:
            all_codes = set(c["industries"])
        if c["universe"] == "sw_l1" and not c["include_comprehensive"]:
            all_codes.discard(COMPREHENSIVE)
        elif c["universe"] == "sw_l1" and COMPREHENSIVE in all_codes and not any(k.startswith("client:") and s is not None and pd.notna(s["values"].get(COMPREHENSIVE)) for k, s in current.items()):
            raise ValueError("综合行业只能在明确纳入且用户提供其因子值时参与。")
        unknown = all_codes - set(data.prices.columns)
        if unknown:
            raise ValueError("Excel没有这些行业的行情：" + ", ".join(sorted(unknown)))
        matrix = pd.DataFrame(index=sorted(all_codes))
        for key, snap in current.items():
            matrix[key] = snap["values"].reindex(matrix.index) if snap is not None else np.nan
        if matrix.empty:
            raise ValueError(f"{_iso(day)}没有可用行业。")
        if matrix.isna().any().any():
            if c["missing_policy"] == "error":
                missing = [f"{i}/{k}" for i, row in matrix.iterrows() for k, v in row.items() if pd.isna(v)]
                raise ValueError(f"{_iso(day)}因子缺失：{', '.join(missing[:12])}；需要用户明确缺失处理。")
            diagnostics["partial_factor_dates"].append(_iso(day))
            keep = matrix.notna().all(axis=1) if c["missing_policy"] == "drop_industry" else matrix.notna().any(axis=1)
            dropped = matrix.index[~keep].tolist()
            if dropped:
                diagnostics["dropped_industries"].append({"date": _iso(day), "industries": dropped})
            matrix = matrix.loc[keep]
        diagnostics["candidate_pools"].append({"date": _iso(day), "industries": matrix.index.tolist()})
        minimum = group["groups"] if group else c["top_n"]
        if len(matrix) < minimum:
            requirement = f"分组数groups={minimum}" if group else f"top_n={minimum}"
            raise ValueError(f"{_iso(day)}可用行业仅{len(matrix)}个，少于{requirement}；不会静默缩减持仓。")
        numerator = {code: Fraction(0) for code in matrix.index}
        denominator = {code: Fraction(0) for code in matrix.index}
        for f in c["factors"]:
            key = f["source"] + ":" + f["field"]
            ranks = matrix[key].rank(ascending=f["direction"] == "lower", method="average").dropna()
            weight = exact_weights[key]
            # Average ranks are integers or half-integers. Keep the percentile
            # and configured decimal weights exact until selection is complete;
            # rounding scores can merge genuinely different weighted rankings.
            for code, rank in ranks.items():
                numerator[code] += Fraction(int(rank * 2), 2 * len(ranks)) * weight
                denominator[code] += weight
        scores = [numerator[code] / denominator[code] for code in matrix.index]
        ranked = pd.DataFrame({"industry": matrix.index, "score": scores}).sort_values(["score", "industry"], kind="mergesort")
        ranked["pool_rank"] = np.arange(1, len(ranked) + 1)
        if group:
            partitions = np.array_split(np.arange(len(ranked)), group["groups"])
            selected = ranked.iloc[partitions[group["group"] - 1]]
            n = len(selected)
            sizes = [len(part) for part in partitions]
            diagnostics["group_sizes"].append({"date": _iso(day), "universe_size": len(ranked),
                                                "group_sizes": sizes, "selected_group": group["group"],
                                                "selected_group_size": n})
            for boundary, split in enumerate(np.cumsum(sizes)[:-1], 1):
                left, right = ranked.iloc[split - 1], ranked.iloc[split]
                if left["score"] == right["score"]:
                    diagnostics["group_boundary_ties"].append({"date": _iso(day),
                        "between_groups": [boundary, boundary + 1], "left_rank": int(split),
                        "right_rank": int(split + 1), "left_industry": left["industry"],
                        "right_industry": right["industry"], "score": float(left["score"]),
                        "resolution": "同分按行业代码升序，保持每组尽量等量"})
        else:
            n = c["top_n"]
            if len(ranked) > n and ranked.iloc[n - 1]["score"] == ranked.iloc[n]["score"]:
                diagnostics["cutoff_ties"].append(_iso(day))
            selected = ranked.head(n)
        weights = c["allocation"].get("weights", [1 / n] * n)
        targets[day] = pd.Series(weights, index=selected["industry"].tolist(), dtype=float)
        signal_dates = {k: {"observation": _iso(s["date"]), "available": _iso(s["available"])} if s else None for k, s in current.items()}
        for position, code, sc, weight in zip(selected["pool_rank"], selected["industry"], selected["score"], weights):
            records.append({"rebalance_date": _iso(day), "industry": code, "rank": int(position),
                            "target_weight": float(weight), "composite_score": float(sc),
                            "signal_dates": signal_dates,
                            "source_rows": {k: int(s["rows"][code]) for k, s in current.items() if s and code in s["rows"]},
                            **({"group": group["group"], "group_count": group["groups"], "group_size": n} if group else {})})
    if not targets:
        raise ValueError("截至结束日期没有完整可执行的调仓信号。")
    return targets, records, diagnostics


def _simulate(prices, targets, end, fee_bps):
    first = min(targets)
    days = prices.index[(prices.index >= first) & (prices.index <= end)]
    if not len(days) or days[0] != first:
        raise ValueError("首个信号日没有可用交易行情。")
    holdings = pd.Series(dtype=float)
    previous = None
    rows = []
    fee_rate = fee_bps / 10000
    for day in days:
        if previous is None:
            nav_before = 1.
        else:
            held = holdings.index[holdings > 0]
            p0 = prices.loc[previous, held]
            p1 = prices.loc[day, held]
            if p0.isna().any() or p1.isna().any() or (p0 <= 0).any() or (p1 <= 0).any() or not np.isfinite(p0).all() or not np.isfinite(p1).all():
                raise ValueError(f"{_iso(day)}持仓行情缺失或非法；拒绝以0收益/前值填充。")
            holdings = holdings.loc[held] * p1 / p0
            nav_before = float(holdings.sum())
        cost = 0.
        if day in targets:
            target = targets[day]
            if target.index.has_duplicates or not np.isfinite(target).all() or (target <= 0).any() or abs(target.sum() - 1) > 1e-8:
                raise ValueError("目标权重无效。")
            trade_prices = prices.loc[day, target.index]
            if trade_prices.isna().any() or not np.isfinite(trade_prices).all() or (trade_prices <= 0).any():
                raise ValueError(f"{_iso(day)}新持仓缺少有效调仓价格。")
            union = holdings.index.union(target.index)
            before_target = target.reindex(union, fill_value=0) * nav_before
            existing = holdings.reindex(union, fill_value=0)
            traded = float((before_target - existing).abs().sum())
            cost = traded * fee_rate
            if cost >= nav_before:
                raise ValueError("费用耗尽组合净值。")
            holdings = target * (nav_before - cost)
        nav = nav_before - cost
        previous_nav = rows[-1]["nav"] if rows else 1.
        rows.append({"date": _iso(day), "nav": nav, "return": nav / previous_nav - 1,
                     "transaction_cost": cost})
        previous = day
    return pd.DataFrame(rows).set_index(pd.to_datetime([r["date"] for r in rows]))


def run_model(data: Any, config: dict, client_factors: pd.DataFrame | None = None) -> dict:
    """Run the workbook strategy or a custom portfolio, with evidence and CSV-ready rows."""
    if not isinstance(config, dict):
        raise ValueError("模型配置必须是JSON对象。")
    universe = normalize_universe(getattr(data, "universe_id", "sw_l1"))
    requested_universe = normalize_universe(config["universe"]) if "universe" in config else universe
    if requested_universe != universe:
        raise ValueError(f"模型行业体系{requested_universe}与行情行业体系{universe}不一致。")
    c, start, end = _settings(dict(config, universe=universe))
    universe_label = getattr(data, "universe_label", get_universe_label(universe))
    metadata = {"universe": universe, "universe_label": universe_label}
    builtin_available = universe == "sw_l1" and getattr(data, "builtin_factors_available", True)
    if not builtin_available:
        if c["mode"] != "custom":
            raise ValueError(f"{universe_label}没有团队持仓或内置因子，仅支持用户因子的custom模型。")
        if any(f["source"] != "client" for f in c["factors"]):
            raise ValueError(f"{universe_label}没有内置因子；所有因子须指定source=client。")
        if c["rebalance"] == "workbook":
            raise ValueError(f"{universe_label}没有团队调仓日；必须明确rebalance为signal_dates、weekly、monthly或daily。")
    prices = data.prices.sort_index()
    if prices.empty or prices.index.has_duplicates or not isinstance(prices.index, pd.DatetimeIndex):
        raise ValueError("行业行情日期索引无效。")
    if start < prices.index.min() or end > prices.index.max():
        raise ValueError(f"请求超过行情覆盖{_iso(prices.index.min())}至{_iso(prices.index.max())}。")
    if c["mode"] == "workbook":
        audit = data.audit()
        if not audit.get("portfolio_passed", audit.get("passed", False)):
            raise ValueError("行业轮动模型规则校验失败，不能宣称复现工作簿对应模型：" + str(audit))
        targets, records = {}, []
        for day, g in data.signals.groupby("调仓日期", sort=True):
            if day > end:
                break
            selected = g[g["持仓权重"] > 0].sort_values("综合排名")
            targets[pd.Timestamp(day)] = selected.set_index("行业代码")["持仓权重"].astype(float)
            for _, r in selected.iterrows():
                records.append({"rebalance_date": _iso(day), "industry": r["行业代码"], "rank": int(r["综合排名"]),
                                "target_weight": float(r["持仓权重"]), "composite_score": None,
                                "signal_dates": {"workbook": _iso(day)}, "source_rows": {"workbook": int(r["来源行号"]) if "来源行号" in r else None}})
        if not targets:
            raise ValueError("请求期间前没有行业轮动策略持仓。")
        diagnostics = {"rule_audit": audit}
    else:
        uses_client = any(f["source"] == "client" for f in c["factors"])
        client = _client_frame(client_factors) if uses_client else None
        if client is not None:
            fields = {f["field"] for f in c["factors"] if f["source"] == "client"}
            unknown = set(client.loc[client["factor"].isin(fields), "industry"]) - set(prices.columns)
            if unknown:
                raise ValueError(f"Excel没有{universe_label}这些行业的行情：" + ", ".join(sorted(map(str, unknown))))
        exact_weights = {f["source"] + ":" + f["field"]: Fraction(str(f["weight"])) for f in config["factors"]}
        targets, records, diagnostics = _custom_targets(data, c, start, end, client, exact_weights)
    first = min(targets)
    if start < first:
        raise ValueError(f"请求起点早于模型首个可执行信号{_iso(first)}；请调整起点或明确缺失规则。")
    full = _simulate(prices, targets, end, c["fee_bps"])
    if c["mode"] == "workbook":
        published = data.nav["行业轮动策略"].reindex(full.index)
        if published.isna().any():
            raise ValueError("行业轮动策略净值缺失，无法验证重建结果。")
        expected = published / published.iloc[0]
        error = float((full["nav"] - expected).abs().max())
        diagnostics["nav_max_absolute_error"] = error
        if error > 1e-8:
            raise ValueError(f"行业轮动策略净值重建与工作簿不符，最大误差{error:g}，拒绝发布复现结果。")
    selected_days = full.index[(full.index >= start) & (full.index <= end)]
    if not len(selected_days):
        raise ValueError("请求期间没有交易日。")
    first_return, last_return = selected_days[0], selected_days[-1]
    earlier = full.index[full.index < first_return]
    base = earlier[-1] if len(earlier) else first_return
    initial = not len(earlier)
    baseline_nav = 1. if initial else float(full.loc[base, "nav"])
    window = full.loc[first_return:last_return]
    output_daily = full.loc[base:last_return].copy()
    output_daily["period_nav"] = output_daily["nav"] / baseline_nav
    output_daily["benchmark_nav"] = None
    output_daily["benchmark_return"] = None
    benchmark = None
    excess = None
    if "中证800R" in data.nav:
        b = data.nav["中证800R"].reindex(output_daily.index)
        if b.notna().all() and np.isfinite(b).all() and (b > 0).all():
            bbase = float(b.loc[base])
            benchmark = _metrics(b.loc[first_return:last_return].values, bbase, not initial)
            br = b.pct_change(fill_method=None)
            if initial:
                br.iloc[0] = 0.
            sr = full.loc[first_return:last_return, "return"]
            er = sr - br.reindex(sr.index)
            if er.isna().any():
                raise ValueError("基准收益缺失。")
            en = (1 + er).cumprod()
            excess = {"daily_difference_compounded": _metrics(en.values, 1., not initial or bool(c["fee_bps"])),
                      "arithmetic_total_return_difference": float(window["nav"].iloc[-1] / baseline_nav - b.loc[last_return] / bbase)}
            output_daily["benchmark_nav"] = b / bbase
            output_daily["benchmark_return"] = br
        else:
            diagnostics["benchmark_unavailable"] = "该区间超出中证800R净值覆盖或存在缺失；未拼接外部数据。"
    else:
        diagnostics["benchmark_unavailable"] = "工作簿没有中证800R列。"
    baseline_target = max(d for d in targets if d <= first_return)
    if first_return in targets and len(earlier):
        predecessors = [d for d in targets if d < first_return]
        if predecessors:
            baseline_target = max(predecessors)
    holdings = [dict(r, **metadata, carried_into_period=pd.Timestamp(r["rebalance_date"]) < start)
                for r in records if baseline_target <= pd.Timestamp(r["rebalance_date"]) <= last_return]
    daily = []
    for day, row in output_daily.iterrows():
        item = row.to_dict()
        item.update(metadata)
        item["is_baseline"] = bool(not initial and day == base)
        for key, value in item.items():
            if isinstance(value, (float, np.floating)) and not math.isfinite(value):
                item[key] = None
        daily.append(item)
    result = {
        **metadata, "model": c, "source": dict(data.source, **metadata), "requested_start": _iso(start), "requested_end": _iso(end),
        "first_signal": _iso(first), "warmup_rebalance_date": _iso(first), "baseline_close": _iso(base), "baseline_kind": "initial_cash" if initial else "previous_trading_close",
        "baseline_nav": baseline_nav, "first_return_date": _iso(first_return), "last_return_date": _iso(last_return),
        "metrics": _metrics(window["nav"].values, baseline_nav, not initial or bool(c["fee_bps"])),
        "benchmark": benchmark, "excess": excess, "daily": daily, "holdings": holdings,
        "diagnostics": diagnostics,
        "assumptions": [
            f"行情仅取已选择的{universe_label}行情来源；已有策略用工作簿导出的目标权重。",
            "收盘调仓，新目标从下一交易日价格收益生效；持仓在调仓之间随价格漂移。",
            "区间包括起始交易日收益，以此前交易日收盘为基点；首个信号日从初始现金1开始，无此前市场收益。",
            "费用按调仓前目标与漂移持仓的绝对金额差乘单边费率估计，于调仓当日收盘扣除；首次建仓也收费。",
            "用户/内置因子仅沿用截至调仓日已可用的最近完整截面，不用未来快照填历史，不逐行业向前填补截面缺项。",
            "自定义组合从报告起点前最近调仓开始模拟其后漂移；首次报告日恰为调仓日时仍从前一期开始。未用更早无关缺失历史阻止当前区间。",
            "daily.nav为模拟账户尺度；daily.period_nav和benchmark_nav统一以区间基点为1，供区间比较。",
            "自定义组合按方向转换为截面百分位名次后加权，较小更好；完全同分按行业代码升序。",
            *(["分组模式按统一方向的合成排名从优到劣分为指定组数，G1最好；数量不能整除时前组多1个，组内等权，同分按行业代码升序划分；持仓rank为全池排序名次。"] if "group_selection" in c else []),
            "周/月频按行情中的历史周期末交易日；若文件尾部早于该期最后工作日，跳过无法确认结束的末期，不推断未知节假日。",
            "自定义/单因子结果是基于已导出排名或用户输入的组合重建，不是未提供原始因子的独立历史实盘，也不是可相加因子贡献。",
        ],
    }
    result["evaluation"] = evaluate_result(result, data.prices.index)
    return result
