"""Causal window alignment, value changes, and independent ranking populations."""
from __future__ import annotations

from collections import defaultdict
import operator

import numpy as np
import pandas as pd

from change_io import METRICS, month_end, require

OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le, "==": operator.eq, "!=": operator.ne}
FIELDS = ["date", "stock_code", "factor", "window", "periods", "previous_date", "second_previous_date", "value", "previous_value", "value_status", "rate_status", "trailing_status", "lower_bound_streak", "current_rank", "previous_rank", "current_pool_n", "previous_pool_n", "fixed_pool_n", "industry", "previous_industry", "industry_status", "current_industry_rank", "previous_industry_rank", "current_industry_n", "previous_industry_n", "fixed_industry_n", *sorted(METRICS)]


def grids(axis, calendar_coverage_end):
    last = {d[:7]: d for d in axis if month_end(d) <= calendar_coverage_end}
    return {"trading": axis, "month_end": list(last.values())}


def scope(obj, full_axis, limit):
    axis = [d for d in full_axis if d <= obj["as_of"]]
    # Monthly endpoints come from the declared complete exchange calendar, never from observed factor rows.
    g = grids(full_axis, limit)
    g = {k: [d for d in v if d <= obj["as_of"]] for k, v in g.items()}
    month_required = any(r["window"] == "month_end" for r in obj["rules"])
    require(full_axis[0] <= obj["start"] <= obj["end"] <= limit, "请求日期不在交易日历声明范围")
    output = [d for d in (g["month_end"] if month_required else axis) if obj["start"] <= d <= obj["end"]]
    if obj["mode"] == "snapshot":
        require(obj["start"] == obj["end"] and len(output) == 1, "快照须指定一个有效观察日（月末条件须指定实际月末交易日）")
    require(output, "日期范围不含可评估的交易日或完整月末")
    # Bound the read range by all required points; streaks report a left-censored lower bound.
    earliest = output[0]
    for r in obj["rules"]:
        a = g[r["window"]]
        i = a.index(output[0])
        n = max(2 * r["periods"], obj["factors"][r["factor"]]["trailing"])
        earliest = min(earliest, a[max(0, i - n)])
    read_axis = [d for d in axis if earliest <= d <= output[-1]]
    if "lookback_start" in obj:
        require(full_axis[0] <= obj["lookback_start"] <= output[0], "lookback_start 超出交易日历或晚于首个观察日")
        earliest = obj["lookback_start"]
        read_axis = [d for d in axis if earliest <= d <= output[-1]]
    require(len(read_axis) <= 3000, "单次读取不得超过 3000 个交易日；请分段")
    retained = set(read_axis)
    return output, read_axis, {k: [d for d in v if d in retained] for k, v in g.items()}


def rank(values, direction):
    n = len(values)
    ranks = values.rank(method="average", ascending=(direction == "lower"))
    return ranks, ((n - ranks) * (100 / (n - 1)) if n > 1 else ranks * 0 + 50)


def industry_rank(values, labels, direction):
    known = labels.notna()
    values, labels = values[known], labels[known]
    group = values.groupby(labels)
    order = group.rank(method="average", ascending=(direction == "lower"))
    counts = group.transform("size")
    pct = ((counts - order) * 100 / (counts - 1)).where(counts > 1, 50)
    return order, pct, counts


class Factor:
    def __init__(self, frame, dates, spec, pool, industry):
        self.values = frame.pivot(index="date", columns="stock_code", values="value").reindex(dates)
        self.spec, self.pool, self.industry = spec, pool, industry
        self.sign = 1 if spec["direction"] == "higher" else -1
        self._ranks = {}
        self._streak = {}

    def cross(self, d):
        if d in self._ranks:
            return self._ranks[d]
        v = self.values.loc[d].dropna() if d is not None else pd.Series(dtype=float)
        if self.pool is not None and d is not None:
            v = v[v.index.isin(self.pool[d])]
        r, p = rank(v, self.spec["direction"])
        labels = pd.Series(self.industry.get(d, {}), dtype=object).reindex(v.index) if self.industry is not None else pd.Series(index=v.index, dtype=object)
        ir, ip, n = industry_rank(v, labels, self.spec["direction"])
        self._ranks[d] = (v, r, p, labels, ir, ip, n)
        return self._ranks[d]

    def streak(self, grid_name, grid):
        if grid_name not in self._streak:
            rows = self.values.loc[grid].to_numpy()
            count = np.full(rows.shape, np.nan)
            censored = np.zeros(rows.shape, dtype=bool)
            run = np.zeros(rows.shape[1], dtype=int)
            for i, row in enumerate(rows):
                present = np.isfinite(row)
                if i == 0:
                    censored[i] = present
                else:
                    comparable = present & np.isfinite(rows[i - 1])
                    sign = np.sign(row * self.sign - rows[i - 1] * self.sign)
                    run = np.where(comparable & (sign == 1), run + 1, np.where(comparable & (sign == 0), run, 0))
                    # A missing observation cannot prove a prior run ended; a measured deterioration can.
                    censored[i] = present & (~comparable | ((sign >= 0) & censored[i - 1]))
                count[i] = np.where(present, run, np.nan)
            self._streak[grid_name] = tuple(pd.DataFrame(v, index=grid, columns=self.values.columns) for v in (count, censored))
        return self._streak[grid_name]

    def compare(self, d, codes, grid_name, grid, n):
        i = grid.index(d)
        p = grid[i - n] if i >= n else None
        pp = grid[i - 2 * n] if i >= 2 * n else None
        v, r, pct, lab, ir, ipct, ic = self.cross(d)
        w, pr, ppct, plab, pir, pipct, pic = self.cross(p)
        idx = pd.Index(codes, name="stock_code")
        a = self.values.loc[d].reindex(idx)
        b = self.values.loc[p].reindex(idx) if p is not None else pd.Series(np.nan, index=idx)
        c = self.values.loc[pp].reindex(idx) if pp is not None else pd.Series(np.nan, index=idx)
        data = pd.DataFrame(index=idx)
        data["value"], data["previous_value"] = a, b
        data["value_status"] = np.select([a.isna(), p is None, b.isna()], ["current_missing", "no_baseline_date", "baseline_missing"], default="ok")
        data["rate_status"] = "unit_unknown"
        data["trailing_status"] = "unit_unknown"
        if self.spec["unit"] is not None or self.spec.get("raw_scale") == "as_reported":
            data["delta"] = a - b
        if self.spec["unit"] is not None:
            delta = data["delta"]
            data["directed_delta"] = self.sign * delta
            data["change_rate"] = delta / b.abs().where(b.ne(0))
            data["directed_change_rate"] = data["change_rate"] * self.sign
            data["acceleration"] = self.sign * (delta - (b - c))
            data["rate_status"] = np.where(data.value_status.ne("ok"), data.value_status, np.where(b.eq(0), "zero_baseline", np.where(b.lt(0), "absolute_negative_baseline", "ok")))
            s, censored = self.streak(grid_name, grid)
            data["streak"] = s.loc[d].reindex(idx)
            data["lower_bound_streak"] = censored.loc[d].reindex(idx).where(a.notna())
            lookback = self.spec["trailing"]
            if i >= lookback:
                prior = self.values.loc[grid[i - lookback:i], :].reindex(columns=idx) * self.sign
                complete = prior.notna().all() & a.notna()
                sd = prior.std(ddof=0)
                data["breakout"] = (a * self.sign > prior.max()).astype(float).where(complete)
                data["anomaly_z"] = ((a * self.sign - prior.mean()) / sd.where(sd.gt(0))).where(complete)
                data["trailing_status"] = np.where(complete, np.where(sd.eq(0), "zero_variance", "ok"), "missing_trailing_value")
            else:
                data["trailing_status"] = "insufficient_trailing_dates"
        fixed = v.index.intersection(w.index)
        _, fp = rank(v.loc[fixed], self.spec["direction"])
        _, fpp = rank(w.loc[fixed], self.spec["direction"])
        same = lab.loc[fixed].notna() & lab.loc[fixed].eq(plab.loc[fixed])
        fi = fixed[same]
        _, fip, fin = industry_rank(v.loc[fi], lab.loc[fi], self.spec["direction"])
        _, fipp, _ = industry_rank(w.loc[fi], lab.loc[fi], self.spec["direction"])
        data["current_rank"], data["previous_rank"] = r.reindex(idx), pr.reindex(idx)
        data["rank_delta"] = (pr - r).reindex(idx)
        data["rank_pct_delta"] = (pct - ppct).reindex(idx)
        data["fixed_rank_pct_delta"] = (fp - fpp).reindex(idx)
        data["pool_residual"] = data.rank_pct_delta - data.fixed_rank_pct_delta
        data["industry"], data["previous_industry"] = lab.reindex(idx), plab.reindex(idx)
        data["industry_status"] = np.select([data.industry.isna() | data.previous_industry.isna(), data.industry.ne(data.previous_industry)], ["unknown_endpoint", "industry_changed"], default="same_industry")
        data["current_industry_rank"], data["previous_industry_rank"] = ir.reindex(idx), pir.reindex(idx)
        data["current_industry_n"], data["previous_industry_n"] = ic.reindex(idx), pic.reindex(idx)
        data["industry_rank_delta"] = (pir - ir).reindex(idx)
        data["industry_rank_pct_delta"] = (ipct - pipct).reindex(idx)
        data["fixed_industry_rank_pct_delta"] = (fip - fipp).reindex(idx)
        data["industry_pool_residual"] = data.industry_rank_pct_delta - data.fixed_industry_rank_pct_delta
        data["fixed_industry_n"] = fin.reindex(idx)
        for name, value in {"date": d, "previous_date": p, "second_previous_date": pp, "window": grid_name, "periods": n, "current_pool_n": len(v), "previous_pool_n": len(w), "fixed_pool_n": len(fixed)}.items():
            data[name] = value
        summary = {"date": d, "window": grid_name, "periods": n, "previous_date": p, "current_pool_n": len(v), "previous_pool_n": len(w), "fixed_pool_n": len(fixed), "current_missing_original_pool": None if self.pool is None else len(self.pool[d]) - len(v), "current_unknown_industry": int(lab.isna().sum()) if self.industry is not None else None}
        return data, summary


def analyze(obj, frame, dates, read_axis, grids_, pool, industry, upstream):
    dense_size = int(frame.groupby("factor").stock_code.nunique().sum()) * len(read_axis)
    require(dense_size <= 12_000_000, "因子矩阵超过 1200 万单元；请分段")
    factors = {f: Factor(part, read_axis, obj["factors"][f], pool, industry) for f, part in frame.groupby("factor", sort=False)}
    for f, spec in obj["factors"].items():
        if f not in factors:
            factors[f] = Factor(frame.iloc[:0], read_axis, spec, pool, industry)
    grouped = defaultdict(list)
    for r in obj["rules"]:
        grouped[(r["factor"], r["window"], r["periods"])].append(r)
    for d in dates:
        original = set(pool[d]) if pool is not None else set().union(*(f.cross(d)[0].index for f in factors.values()))
        codes = sorted(original if upstream is None else original & upstream[d])
        metrics, events, pools = [], [], []
        saw_unknown = pd.Series(False, index=codes, dtype=bool)
        saw_false = saw_unknown.copy()
        for (f, w, n), rules in grouped.items():
            data, audit = factors[f].compare(d, codes, w, grids_[w], n)
            data["factor"] = f
            data = data.reset_index().reindex(columns=FIELDS)
            for name in METRICS:
                data[name] = pd.to_numeric(data[name], errors="coerce").replace([np.inf, -np.inf], np.nan)
            metrics.append(data)
            pools.append({"factor": f, **audit})
            for r in rules:
                vals = data[r["metric"]].to_numpy()
                known = np.isfinite(vals)
                truth = known & OPS[r["op"]](vals, r["value"])
                if r["metric"] == "streak":
                    censored = data.lower_bound_streak.eq(True).to_numpy()
                    if r["op"] in (">", ">="):
                        provable = truth
                    elif r["op"] in ("<", "<="):
                        provable = ~truth
                    else:
                        provable = vals > r["value"]
                    known &= ~censored | provable
                saw_unknown |= ~known
                saw_false |= known & ~truth
                detail = data.value_status.mask(data.value_status.eq("ok"), "not_comparable")
                if "rate" in r["metric"]:
                    detail = data.rate_status
                elif r["metric"] in ("breakout", "anomaly_z"):
                    detail = data.trailing_status
                elif r["metric"] == "streak":
                    detail = detail.mask(data.lower_bound_streak.eq(True), "censored_streak")
                elif r["metric"] == "acceleration":
                    detail = detail.mask(data.value_status.eq("ok"), "missing_second_baseline")
                events.append(pd.DataFrame({"date": d, "stock_code": codes, "rule_id": r["id"], "factor": f, "window": w, "periods": n, "previous_date": audit["previous_date"], "metric": r["metric"], "metric_value": vals, "op": r["op"], "threshold": r["value"], "outcome": np.where(known, np.where(truth, "pass", "fail"), "unknown"), "detail": np.where(known, "", detail)}))
        selected = ~saw_unknown & ~saw_false
        candidates = pd.DataFrame({"date": d, "stock_code": codes, "selected": selected.to_numpy(dtype=int), "reason": np.where(selected, "all_conditions_pass", np.where(saw_false, "condition_failed", "unknown_condition"))})
        daily = {"date": d, "original_pool_n": len(original), "filter_selected_n": len(upstream[d]) if upstream is not None else None, "filter_outside_original_n": len(upstream[d] - original) if upstream is not None else None, "evaluated_n": len(codes), "selected_n": int(selected.sum()), "unknown_condition_n": int(saw_unknown.sum())}
        yield candidates, pd.concat(metrics, ignore_index=True), pd.concat(events, ignore_index=True), pd.DataFrame(pools), daily
