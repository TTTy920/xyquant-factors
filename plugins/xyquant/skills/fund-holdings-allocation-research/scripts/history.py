"""Half-year observations. Never carry a holding, contract or index weight into another period."""

from collections import Counter
from math import isclose

from fund_data import DataError, _exact_date, _period_filter


def _half(value):
    """Return a serial half-year number. A month denotes its own report end only."""
    date = _period_filter(value)
    if isinstance(date, tuple):
        year, month = date
    else:
        year, month = date.year, date.month
        if date.day != (30 if month == 6 else 31):
            raise DataError("历史分析须指定 6 月末或 12 月末。", "invalid_date")
    if month not in (6, 12):
        raise DataError("历史分析仅支持半年报和年报。", "invalid_date")
    return 2 * year + (month == 12)


def _date(half):
    return f"{half // 2:04d}-" + ("12-31" if half % 2 else "06-30")


def _extract(period, result):
    """Retain sector bounds, source dates and weights without duplicating all stock records."""
    fund = result["fund"]
    if fund["period"] != period or fund["scope"] != "full":
        raise DataError("实际持仓与要求的报告期或披露范围不一致。", "invalid_holdings")
    row = dict(period=period, status=result["status"], reason=result.get("reason"),
               fund={k: fund.get(k) for k in ("release_date", "classification_date",
                     "stock_count", "weight_sum_pct", "unclassified_pct", "stock_position_pct",
                     "unclassified_count", "classified_pct", "industry_basis")},
               benchmark_selection=result.get("benchmark_selection"),
               benchmark=result.get("benchmark"), quality=result.get("quality"), industries=[])
    if result["status"] != "ok":
        row["reason"] = row["reason"] or "本期无法核实完整的基金与基准配置。"
        # The fund's own exposure is still useful, but the relative column must stay empty.
        row["fund"]["industries"] = fund.get("industries", [])
        return row
    for item in result["industries"]:
        if item["sector"] == "未分类":
            continue
        row["industries"].append({k: item[k] for k in (
            "sector", "fund_pct", "index_pct", "gap_pp", "gap_lower_pp", "gap_upper_pp", "direction"
        )})
    if not row["industries"]:
        row.update(status="classification_missing", reason="本期没有可比较的申万一级行业。")
    return row


def _switches(observations):
    """Compare adjacent observed contracts only. A weight change has no implied trading signal."""
    switches = []
    for older, newer in zip(observations, observations[1:]):
        a, b = older.get("benchmark_selection"), newer.get("benchmark_selection")
        if not a or not b:
            continue
        x, y = a["ratios"], b["ratios"]
        changed = x.keys() != y.keys() or any(not isclose(x[k], y[k], abs_tol=1e-10) for k in x)
        raw_changed = a.get("raw") != b.get("raw")
        if changed or raw_changed:
            switches.append({"from_period": older["period"], "to_period": newer["period"],
                             "contract_changed": raw_changed, "equity_mix_changed": changed,
                             "before": x, "after": y})
    return switches


def _sector_summary(valid):
    """Order by latest comparable gap, then place unconfirmed and absent industries last."""
    counts = {}
    for obs in valid:
        for row in obs["industries"]:
            counts.setdefault(row["sector"], Counter())[row["direction"]] += 1
    latest = {r["sector"]: r for r in valid[-1]["industries"]} if valid else {}
    def order(name):
        row = latest.get(name)
        if row is None or row["direction"] == "待确认":
            return (1, 0, name)
        return (0, -row["gap_pp"], name)
    return [{"sector": name, "over": counts[name]["超配"], "under": counts[name]["低配"],
             "flat": counts[name]["持平"], "uncertain": counts[name]["待确认"],
             "observed": sum(counts[name].values())} for name in sorted(counts, key=order)]


def run_history(root, store, fund, when, start, override, as_of, observation):
    """Build one snapshot per calendar half year. Missing periods remain explicit."""
    code = fund["initial_code"]
    cutoff = _exact_date(as_of, "披露截至日") if as_of else None
    left = _half(start) if start is not None else None
    latest = None
    if when is None:
        latest = store.holdings(code, "full", as_of=as_of)
        when = latest["period"]
    right = _half(when)
    if left is None:
        left = max(2, right - 5)
    if left > right:
        raise DataError("开始报告期晚于结束报告期。", "invalid_date")
    periods = [_date(h) for h in range(left, right + 1)]
    observations = []
    for period in periods:
        try:
            if cutoff and period > as_of:
                raise DataError("本期报告期末晚于披露截至日。", "no_holdings")
            holding = (latest if latest and period == latest["period"]
                       else store.holdings(code, "full", date=period, as_of=as_of))
            if holding["period"] != period or holding["scope"] != "full":
                raise DataError("缺少本期完整持仓。", "no_holdings")
            release = holding.get("release_date")
            if not release or _exact_date(release, "信息发布日期").isoformat() < period:
                raise DataError("完整持仓的披露日期缺失或早于报告期末。", "invalid_release")
            if cutoff and release > as_of:
                raise DataError("截至指定日期完整持仓尚未披露。", "no_holdings")
            obs = _extract(period, observation(root, fund, holding, override, "compare"))
        except DataError as exc:
            obs = dict(period=period, status=exc.code, reason=str(exc), industries=[])
        observations.append(obs)
    valid = [obs for obs in observations if obs["status"] == "ok"]
    missing = [obs["period"] for obs in observations if obs["status"] != "ok"]
    summary = _sector_summary(valid)
    from quality_controls import classification_peaks
    return {
        "peak_unclassified": classification_peaks({"observations": observations}),
        "status": "ok" if valid else "unavailable",
        "reason": (None if not missing else f"有 {len(missing)} 期无法比较，原因见各期记录。"),
        "coverage": "none" if not valid else "partial" if missing else "full",
        "scope": "full", "as_of": as_of, "benchmark_override": override,
        "periods": periods, "valid_count": len(valid), "missing_periods": missing,
        "observations": observations, "benchmark_switches": _switches(observations),
        "sectors": [row["sector"] for row in summary], "sector_summary": summary,
    }
