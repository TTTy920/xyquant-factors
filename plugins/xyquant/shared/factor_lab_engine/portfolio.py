"""Quantile layering, monotonicity, long/short/long-short, benchmark comparison, weight-drift turnover & costs."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Sequence

import numpy as np
import pandas as pd

from .contracts import CostModel, DataContractError, EXECUTION_MODES, is_a_share
from .ic_stats import _exact_spearman

TRADING_DAYS_PER_YEAR = 252.0


def assign_quantiles(factor_s: pd.Series, n_groups: int = 5, *, direction: int = 1) -> pd.Series:
    """Assign deterministic rank-based quantile groups 1..n_groups handling ties safely.

    direction=+1: higher factor -> higher group (Group n_groups = Long).
    direction=-1: lower factor -> higher group (Group n_groups = Long).
    Constant cross-sections return an empty Series (cannot be stratified).
    """
    if type(n_groups) is not int or n_groups < 2:
        raise DataContractError("n_groups must be an integer >= 2")
    if direction not in (1, -1):
        raise DataContractError("direction must be 1 or -1")

    vals = pd.to_numeric(factor_s, errors="coerce").astype(float)
    vals = vals[np.isfinite(vals.to_numpy(dtype=float))]
    if len(vals) < n_groups or vals.nunique() < 2:
        return pd.Series(dtype=int)

    directed = vals * float(direction)
    ranks = directed.rank(method="average").to_numpy(dtype=float)
    n = float(len(ranks))
    buckets = np.minimum(n_groups, np.floor((ranks - 1.0) * n_groups / n).astype(int) + 1)
    return pd.Series(buckets, index=directed.index, dtype=int)


def _perf_stats(
    daily_returns: pd.Series,
    *,
    initial_return: float = 0.0,
    halted: bool = False,
    halt_date: str | None = None,
    halt_reason: str | None = None,
    halt_codes: Sequence[str] = (),
    valid_through: str | None = None,
) -> dict[str, Any]:
    """Compute performance metrics over holding days while incorporating day-0 entry cost.

    When halted=True, full-period summary stats are explicitly None (never misleading complete-period
    figures), while valid pre-halt history stats are preserved under 'pre_halt_history'.
    When initial_return == 0.0 and halted=False, gross and zero-cost net metrics are bit-identical.
    """
    raw = pd.to_numeric(daily_returns, errors="coerce").to_numpy(dtype=float)
    arr = raw[np.isfinite(raw)]
    n = int(len(arr))
    init_r = float(initial_return) if math.isfinite(initial_return) else 0.0
    start_nav = 1.0 + init_r

    def _compute(vec: np.ndarray) -> dict[str, Any]:
        cnt = int(len(vec))
        if cnt == 0:
            if init_r != 0.0:
                return {
                    "n_days": 0,
                    "total_return": init_r,
                    "annual_return": None,
                    "annual_volatility": None,
                    "sharpe": None,
                    "max_drawdown": min(0.0, init_r),
                    "win_rate": None,
                }
            return {
                "n_days": 0,
                "total_return": None,
                "annual_return": None,
                "annual_volatility": None,
                "sharpe": None,
                "max_drawdown": None,
                "win_rate": None,
            }
        nav = start_nav * np.cumprod(1.0 + vec)
        total_ret = float(nav[-1] - 1.0)
        ann_ret = float(nav[-1] ** (TRADING_DAYS_PER_YEAR / cnt) - 1.0) if nav[-1] > 0.0 else -1.0
        ann_vol = float(vec.std(ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR)) if cnt > 1 else None
        sharpe = float(ann_ret / ann_vol) if (ann_vol is not None and ann_vol > 0.0) else None
        nav_path = np.concatenate(([1.0, start_nav], nav))
        peaks = np.maximum.accumulate(nav_path)
        dd = nav_path[1:] / peaks[1:] - 1.0
        max_dd = float(dd.min()) if len(dd) else 0.0
        win_rate = float((vec > 0.0).mean())
        return {
            "n_days": cnt,
            "total_return": total_ret,
            "annual_return": ann_ret,
            "annual_volatility": ann_vol,
            "sharpe": sharpe,
            "max_drawdown": max_dd,
            "win_rate": win_rate,
        }

    if halted:
        pre_halt = _compute(arr)
        pre_halt["valid_through"] = valid_through
        return {
            "status": "incomplete_unpriceable",
            "is_complete": False,
            "halted": True,
            "halt_date": halt_date,
            "halt_reason": halt_reason,
            "halt_codes": list(halt_codes),
            "valid_through": valid_through,
            "n_days": n,
            "total_return": None,
            "annual_return": None,
            "annual_volatility": None,
            "sharpe": None,
            "max_drawdown": None,
            "win_rate": None,
            "pre_halt_history": pre_halt,
        }

    stats = _compute(arr)
    stats.update(
        {
            "status": "complete",
            "is_complete": True,
            "halted": False,
            "halt_date": None,
            "halt_reason": None,
            "halt_codes": [],
            "valid_through": valid_through,
        }
    )
    return stats


def _mark_to_market(
    weights: dict[str, float],
    prev_prices: pd.Series,
    curr_prices: pd.Series,
    curr_listed: pd.Series | None = None,
) -> tuple[float | None, dict[str, float], list[tuple[str, str]]]:
    """Mark-to-market weights from t-1 to t.

    If ANY held stock cannot be priced (missing/non-positive price, delisted listed==0,
    or unknown listing status listed=NaN), returns (None, {}, issues) so the caller halts
    the NAV chain rather than filling 0% or renormalizing.
    """
    if not weights:
        return 0.0, {}, []

    issues: list[tuple[str, str]] = []
    returns_by_code: dict[str, float] = {}

    for code in sorted(weights.keys()):
        p0 = prev_prices.get(code, np.nan)
        p1 = curr_prices.get(code, np.nan)
        price_ok = np.isfinite(p0) and p0 > 0.0 and np.isfinite(p1) and p1 > 0.0

        lst_issue: str | None = None
        if curr_listed is not None:
            lst = curr_listed.get(code, np.nan)
            if not np.isfinite(lst):
                lst_issue = "unknown_listed_status"
            elif float(lst) != 1.0:
                lst_issue = "delisted_unsettled"

        if lst_issue is not None:
            issues.append((code, lst_issue))
            continue
        if not price_ok:
            issues.append((code, "missing_or_nonpositive_price"))
            continue

        returns_by_code[code] = float(p1 / p0 - 1.0)

    if issues:
        return None, {}, issues

    port_ret = 0.0
    grown: dict[str, float] = {}
    for code, w in weights.items():
        r = returns_by_code[code]
        port_ret += w * r
        grown[code] = w * (1.0 + r)

    denom = 1.0 + port_ret
    if denom > 1e-12:
        drifted = {c: v / denom for c, v in grown.items() if abs(v / denom) > 1e-14}
    else:
        drifted = {}
    return float(port_ret), drifted, []


def _turnover_and_cost(
    drifted: dict[str, float],
    target: dict[str, float],
    cost_model: CostModel,
    *,
    is_short_leg: bool = False,
) -> tuple[float, float, float, float, float]:
    """Compute per-stock actual buy/sell turnover and proportional cost from drifted -> target.

    - Long leg (is_short_leg=False):
        increase weight (target > drifted) -> BUY (buy_cost_rate)
        decrease weight (target < drifted) -> SELL (sell_cost_rate)
    - Short leg (is_short_leg=True):
        increase short weight (target > drifted) -> SELL SHORT (sell_cost_rate)
        decrease short weight (target < drifted) -> BUY TO COVER (buy_cost_rate)
    Returns (buy_turnover, sell_turnover, one_way_turnover, two_way_turnover, cost).
    """
    codes = set(drifted) | set(target)
    inc_to = 0.0
    dec_to = 0.0
    for c in sorted(codes):
        diff = target.get(c, 0.0) - drifted.get(c, 0.0)
        if diff > 0.0:
            inc_to += diff
        elif diff < 0.0:
            dec_to += -diff

    if is_short_leg:
        sell_to = inc_to  # open / add short = sell
        buy_to = dec_to   # cover / reduce short = buy
    else:
        buy_to = inc_to   # open / add long = buy
        sell_to = dec_to  # close / reduce long = sell

    one_way = 0.5 * (buy_to + sell_to)
    two_way = buy_to + sell_to
    cost = buy_to * cost_model.buy_cost_rate + sell_to * cost_model.sell_cost_rate
    return buy_to, sell_to, one_way, two_way, cost


@dataclass
class QuantileBacktestResult:
    """Layered quantile portfolio backtest result with realistic weight-drift turnover, costs & halt tracking."""

    n_groups: int
    direction: int
    daily_returns: pd.DataFrame
    rebalance_log: pd.DataFrame
    group_summary: pd.DataFrame
    monotonicity: dict[str, Any]
    portfolio_summary: dict[str, Any]
    benchmark_info: dict[str, Any]
    cost_model: dict[str, Any]
    warnings: list[str]
    status: str = "complete"
    unpriceable_events: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(columns=["date", "leg", "stock_code", "reason"])
    )
    leg_status: dict[str, dict[str, Any]] = field(default_factory=dict)


def run_quantile_backtest(
    factor_wide: pd.DataFrame,
    price_wide: pd.DataFrame,
    listed_wide: pd.DataFrame,
    calendar: Sequence[str],
    rebalance_dates: Sequence[str],
    *,
    n_groups: int = 5,
    universe_mask: pd.DataFrame | None = None,
    direction: int = 1,
    min_stocks: int = 20,
    cost_model: CostModel | None = None,
    benchmark_returns: pd.Series | None = None,
    benchmark_name: str | None = None,
    execution_mode: str = "close_to_close",
    authorized_codes: Sequence[str] | None = None,
    price_through: str | None = None,
) -> QuantileBacktestResult:
    """Run layered quantile backtest with realistic daily weight drift, asymmetric short/long costs, and NAV halt."""
    if execution_mode not in EXECUTION_MODES:
        raise DataContractError(f"invalid execution_mode: {execution_mode}")
    cm = cost_model if cost_model is not None else CostModel()
    dates = list(calendar)
    idx_map = {d: i for i, d in enumerate(dates)}
    price_cap = price_through if price_through is not None else dates[-1]
    exec_offset = 0 if execution_mode == "close_to_close" else 1
    authorized_set = set(authorized_codes) if authorized_codes is not None else None

    warnings: list[str] = [cm.note]

    # Map execution_date -> signal_date
    exec_to_signal: dict[str, str] = {}
    for sig in rebalance_dates:
        if sig not in idx_map:
            continue
        exec_idx = idx_map[sig] + exec_offset
        if exec_idx >= len(dates):
            continue
        exec_d = dates[exec_idx]
        if exec_d <= price_cap:
            exec_to_signal[exec_d] = sig

    if benchmark_returns is not None:
        benchmark_info = {
            "benchmark_kind": "supplied_benchmark",
            "is_official_index": True,
            "benchmark_label": benchmark_name or "supplied_benchmark",
            "disclaimer": "User-supplied benchmark return series.",
        }
    else:
        benchmark_info = {
            "benchmark_kind": "same_universe_equal_weight",
            "is_official_index": False,
            "benchmark_label": "同股票池等权对照（非官方指数基准）",
            "disclaimer": "未提供官方指数基准；当前对照为同股票池等权组合，不代表官方指数表现。",
        }
        warnings.append(benchmark_info["disclaimer"])

    if not exec_to_signal:
        warnings.append("No valid rebalance execution dates fall within available price range.")
        return QuantileBacktestResult(
            n_groups=n_groups,
            direction=direction,
            daily_returns=pd.DataFrame(),
            rebalance_log=pd.DataFrame(),
            group_summary=pd.DataFrame(),
            monotonicity={
                "status": "no_result",
                "gross_spearman": None,
                "net_spearman": None,
                "is_strictly_monotonic_gross": False,
                "is_strictly_monotonic_net": False,
                "step_consistency_gross": None,
                "step_consistency_net": None,
                "top_bottom_spread_gross_ann": None,
                "top_bottom_spread_net_ann": None,
            },
            portfolio_summary={},
            benchmark_info=benchmark_info,
            cost_model=cm.to_dict(),
            warnings=warnings,
            status="no_result",
        )

    first_exec = min(exec_to_signal.keys())
    start_idx = idx_map[first_exec]
    end_idx = max(i for i, d in enumerate(dates) if d <= price_cap)
    sim_dates = dates[start_idx : end_idx + 1]

    group_weights: dict[int, dict[str, float]] = {g: {} for g in range(1, n_groups + 1)}
    ew_weights: dict[str, float] = {}

    # Permanent halt state per base leg (never auto-revives once halted)
    base_legs = [f"group_{g}" for g in range(1, n_groups + 1)] + ["equal_weight"]
    halt_info: dict[str, dict[str, Any]] = {
        leg: {
            "halted": False,
            "halt_date": None,
            "halt_reason": None,
            "halt_codes": [],
            "valid_through": None,
        }
        for leg in base_legs
    }

    daily_rows: list[dict[str, Any]] = []
    rebal_rows: list[dict[str, Any]] = []
    unpriceable_event_rows: list[dict[str, Any]] = []
    short_borrow_daily = cm.short_borrow_annual / TRADING_DAYS_PER_YEAR

    for step, dt in enumerate(sim_dates):
        prev_dt = sim_dates[step - 1] if step > 0 else None
        curr_prices = price_wide.loc[dt] if dt in price_wide.index else pd.Series(dtype=float)
        curr_listed = listed_wide.loc[dt] if dt in listed_wide.index else pd.Series(dtype=float)
        prev_prices = (
            price_wide.loc[prev_dt]
            if prev_dt is not None and prev_dt in price_wide.index
            else pd.Series(dtype=float)
        )

        day_unpriceable_legs: list[str] = []
        day_unpriceable_pairs: dict[str, str] = {}

        # 1. Mark-to-market existing portfolios from t-1 to t
        g_gross: dict[int, float] = {}
        g_drifted: dict[int, dict[str, float]] = {}
        for g in range(1, n_groups + 1):
            leg_name = f"group_{g}"
            if halt_info[leg_name]["halted"]:
                g_gross[g] = float("nan")
                g_drifted[g] = {}
            elif step == 0:
                g_gross[g] = 0.0
                g_drifted[g] = {}
                halt_info[leg_name]["valid_through"] = dt
            else:
                r_g, dr_g, issues_g = _mark_to_market(group_weights[g], prev_prices, curr_prices, curr_listed)
                if issues_g:
                    halt_info[leg_name]["halted"] = True
                    halt_info[leg_name]["halt_date"] = dt
                    halt_info[leg_name]["halt_codes"] = [c for c, _ in issues_g]
                    halt_info[leg_name]["halt_reason"] = "; ".join(f"{c}:{rsn}" for c, rsn in issues_g)
                    g_gross[g] = float("nan")
                    g_drifted[g] = {}
                    group_weights[g] = {}
                    day_unpriceable_legs.append(leg_name)
                    for c, rsn in issues_g:
                        day_unpriceable_pairs[c] = rsn
                        unpriceable_event_rows.append(
                            {"date": dt, "leg": leg_name, "stock_code": c, "reason": rsn}
                        )
                else:
                    assert r_g is not None
                    g_gross[g] = r_g
                    g_drifted[g] = dr_g
                    halt_info[leg_name]["valid_through"] = dt

        if halt_info["equal_weight"]["halted"]:
            ew_gross = float("nan")
            ew_drifted: dict[str, float] = {}
        elif step == 0:
            ew_gross = 0.0
            ew_drifted = {}
            halt_info["equal_weight"]["valid_through"] = dt
        else:
            r_ew, dr_ew, issues_ew = _mark_to_market(ew_weights, prev_prices, curr_prices, curr_listed)
            if issues_ew:
                halt_info["equal_weight"]["halted"] = True
                halt_info["equal_weight"]["halt_date"] = dt
                halt_info["equal_weight"]["halt_codes"] = [c for c, _ in issues_ew]
                halt_info["equal_weight"]["halt_reason"] = "; ".join(f"{c}:{rsn}" for c, rsn in issues_ew)
                ew_gross = float("nan")
                ew_drifted = {}
                ew_weights = {}
                day_unpriceable_legs.append("equal_weight")
                for c, rsn in issues_ew:
                    day_unpriceable_pairs[c] = rsn
                    unpriceable_event_rows.append(
                        {"date": dt, "leg": "equal_weight", "stock_code": c, "reason": rsn}
                    )
            else:
                assert r_ew is not None
                ew_gross = r_ew
                ew_drifted = dr_ew
                halt_info["equal_weight"]["valid_through"] = dt

        # 2. Rebalance active (non-halted) legs if dt is a rebalance execution date
        g_cost: dict[int, float] = {g: 0.0 for g in range(1, n_groups + 1)}
        g_buy_to: dict[int, float] = {g: 0.0 for g in range(1, n_groups + 1)}
        g_sell_to: dict[int, float] = {g: 0.0 for g in range(1, n_groups + 1)}
        g_one_way_to: dict[int, float] = {g: 0.0 for g in range(1, n_groups + 1)}
        g_two_way_to: dict[int, float] = {g: 0.0 for g in range(1, n_groups + 1)}
        # Independent short-leg (sell-to-open, buy-to-cover) tracking for Long-Short portfolio
        short_leg_buy_cover_to = 0.0
        short_leg_sell_open_to = 0.0
        short_leg_cost = 0.0

        ew_cost = 0.0
        ew_one_way_to = 0.0
        ew_two_way_to = 0.0
        n_valid_today = 0

        if dt in exec_to_signal:
            sig_d = exec_to_signal[dt]
            listed_sig = listed_wide.loc[sig_d] if sig_d in listed_wide.index else pd.Series(dtype=float)
            if universe_mask is not None:
                if sig_d in universe_mask.index:
                    u_row = universe_mask.loc[sig_d]
                    raw_pool = sorted(c for c in u_row.index if bool(u_row[c]) and not pd.isna(u_row[c]))
                    pool = [
                        c
                        for c in raw_pool
                        if c in listed_sig.index and np.isfinite(listed_sig[c]) and float(listed_sig[c]) == 1.0
                    ]
                else:
                    pool = []
            else:
                pool = sorted(c for c, val in listed_sig.items() if val == 1.0 and is_a_share(c))

            if authorized_set is not None:
                pool = [c for c in pool if c in authorized_set]

            fac_s = (
                factor_wide.loc[sig_d].reindex(pool)
                if sig_d in factor_wide.index
                else pd.Series(np.nan, index=pool, dtype=float)
            )
            exec_p = curr_prices.reindex(pool)
            valid_mask = (
                np.isfinite(pd.to_numeric(fac_s, errors="coerce").to_numpy(dtype=float))
                & np.isfinite(pd.to_numeric(exec_p, errors="coerce").to_numpy(dtype=float))
                & (pd.to_numeric(exec_p, errors="coerce").to_numpy(dtype=float) > 0.0)
            )
            valid_fac = pd.to_numeric(fac_s.iloc[valid_mask], errors="coerce").astype(float)
            n_valid_today = int(len(valid_fac))

            can_rebalance = n_valid_today >= max(min_stocks, n_groups) and valid_fac.nunique() >= 2
            groups = assign_quantiles(valid_fac, n_groups=n_groups, direction=direction) if can_rebalance else pd.Series(dtype=int)

            for g in range(1, n_groups + 1):
                leg_name = f"group_{g}"
                if halt_info[leg_name]["halted"]:
                    # Never auto-revive a halted leg
                    g_buy_to[g] = float("nan")
                    g_sell_to[g] = float("nan")
                    g_one_way_to[g] = float("nan")
                    g_two_way_to[g] = float("nan")
                    g_cost[g] = float("nan")
                    continue
                if can_rebalance:
                    members = groups.index[groups == g].tolist()
                    target = {c: 1.0 / len(members) for c in members} if members else {}
                else:
                    target = {}

                bt, st, ow, tw, cost_g = _turnover_and_cost(g_drifted[g], target, cm, is_short_leg=False)
                g_buy_to[g] = bt
                g_sell_to[g] = st
                g_one_way_to[g] = ow
                g_two_way_to[g] = tw
                g_cost[g] = cost_g

                if g == 1:
                    s_bt, s_st, _, _, s_cost = _turnover_and_cost(g_drifted[1], target, cm, is_short_leg=True)
                    short_leg_buy_cover_to = s_bt
                    short_leg_sell_open_to = s_st
                    short_leg_cost = s_cost

                group_weights[g] = target

            if halt_info["group_1"]["halted"]:
                short_leg_buy_cover_to = float("nan")
                short_leg_sell_open_to = float("nan")
                short_leg_cost = float("nan")

            if halt_info["equal_weight"]["halted"]:
                ew_one_way_to = float("nan")
                ew_two_way_to = float("nan")
                ew_cost = float("nan")
            else:
                ew_target = {c: 1.0 / len(valid_fac) for c in valid_fac.index.tolist()} if can_rebalance else {}
                _, _, ew_ow, ew_tw, ew_c = _turnover_and_cost(ew_drifted, ew_target, cm, is_short_leg=False)
                ew_one_way_to = ew_ow
                ew_two_way_to = ew_tw
                ew_cost = ew_c
                ew_weights = ew_target

            ls_cost_rebal = (
                g_cost[n_groups] + short_leg_cost
                if (not halt_info[f"group_{n_groups}"]["halted"] and not halt_info["group_1"]["halted"])
                else float("nan")
            )
            rebal_rows.append(
                {
                    "signal_date": sig_d,
                    "execution_date": dt,
                    "status": "rebalanced" if can_rebalance else "skipped_invalid_cross_section",
                    "n_valid": n_valid_today,
                    "long_buy_turnover": g_buy_to[n_groups],
                    "long_sell_turnover": g_sell_to[n_groups],
                    "long_one_way_turnover": g_one_way_to[n_groups],
                    "long_two_way_turnover": g_two_way_to[n_groups],
                    "long_cost": g_cost[n_groups],
                    "short_buy_turnover": g_buy_to[1],
                    "short_sell_turnover": g_sell_to[1],
                    "short_one_way_turnover": g_one_way_to[1],
                    "short_two_way_turnover": g_two_way_to[1],
                    "short_cost": g_cost[1],
                    "short_leg_sell_open_turnover": short_leg_sell_open_to,
                    "short_leg_buy_cover_turnover": short_leg_buy_cover_to,
                    "short_leg_cost": short_leg_cost,
                    "ls_cost": ls_cost_rebal,
                    "ew_one_way_turnover": ew_one_way_to,
                    "ew_two_way_turnover": ew_two_way_to,
                    "ew_cost": ew_cost,
                }
            )
        else:
            for g in range(1, n_groups + 1):
                if not halt_info[f"group_{g}"]["halted"]:
                    group_weights[g] = g_drifted[g]
                else:
                    g_one_way_to[g] = float("nan")
                    g_cost[g] = float("nan")
            if not halt_info["equal_weight"]["halted"]:
                ew_weights = ew_drifted
            else:
                ew_one_way_to = float("nan")
                ew_cost = float("nan")
            if halt_info["group_1"]["halted"]:
                short_leg_cost = float("nan")

        # 3. Record daily gross & net returns (NaN for halted legs and dependent composites)
        row: dict[str, Any] = {
            "date": dt,
            "is_rebalance": dt in exec_to_signal,
            "n_valid": n_valid_today,
            "n_unpriceable_holdings": len(day_unpriceable_pairs),
            "unpriceable_legs": ",".join(day_unpriceable_legs),
            "unpriceable_codes": ",".join(sorted(day_unpriceable_pairs.keys())),
            "unpriceable_reasons": "; ".join(f"{c}:{day_unpriceable_pairs[c]}" for c in sorted(day_unpriceable_pairs.keys())),
        }

        g_net: dict[int, float] = {}
        for g in range(1, n_groups + 1):
            if halt_info[f"group_{g}"]["halted"]:
                net_r = float("nan")
            else:
                net_r = g_gross[g] if g_cost[g] == 0.0 else (1.0 + g_gross[g]) * (1.0 - g_cost[g]) - 1.0
            g_net[g] = net_r
            row[f"group_{g}_gross"] = g_gross[g]
            row[f"group_{g}_net"] = net_r
            row[f"group_{g}_turnover"] = g_one_way_to[g]
            row[f"group_{g}_cost"] = g_cost[g]

        if halt_info["equal_weight"]["halted"]:
            ew_net = float("nan")
        else:
            ew_net = ew_gross if ew_cost == 0.0 else (1.0 + ew_gross) * (1.0 - ew_cost) - 1.0

        if benchmark_returns is not None:
            if dt in benchmark_returns.index and np.isfinite(benchmark_returns.loc[dt]):
                bm_ret = float(benchmark_returns.loc[dt])
            else:
                bm_ret = float("nan")
        else:
            bm_ret = ew_gross  # NaN automatically if equal_weight halted

        long_halted = halt_info[f"group_{n_groups}"]["halted"]
        short_halted = halt_info["group_1"]["halted"]
        long_gross = g_gross[n_groups]
        long_net = g_net[n_groups]
        short_gross = g_gross[1]
        short_net = g_net[1]

        if long_halted or short_halted:
            ls_gross = float("nan")
            ls_net = float("nan")
        else:
            ls_gross = long_gross - short_gross
            # Deduct long-leg cost + actual short-leg directional cost (sell-to-open, buy-to-cover) + borrow fee
            ls_cost = g_cost[n_groups] + short_leg_cost
            ls_borrow = short_borrow_daily if (step > 0 and bool(g_drifted[1])) else 0.0
            ls_net = ls_gross if (ls_cost == 0.0 and ls_borrow == 0.0) else (ls_gross - ls_cost - ls_borrow)

        long_ex_gross = (long_gross - bm_ret) if (not long_halted and np.isfinite(bm_ret)) else float("nan")
        long_ex_net = (long_net - bm_ret) if (not long_halted and np.isfinite(bm_ret)) else float("nan")

        row.update(
            {
                "long_gross": long_gross,
                "long_net": long_net,
                "short_gross": short_gross,
                "short_net": short_net,
                "long_short_gross": ls_gross,
                "long_short_net": ls_net,
                "equal_weight_gross": ew_gross,
                "equal_weight_net": ew_net,
                "benchmark_return": bm_ret,
                "long_excess_gross": long_ex_gross,
                "long_excess_net": long_ex_net,
                "long_turnover": g_one_way_to[n_groups],
                "short_turnover": g_one_way_to[1],
                "ew_turnover": ew_one_way_to,
            }
        )
        daily_rows.append(row)

    daily_df = pd.DataFrame(daily_rows)
    rebal_df = pd.DataFrame(rebal_rows)
    unpriceable_df = pd.DataFrame(
        unpriceable_event_rows, columns=["date", "leg", "stock_code", "reason"]
    )

    # Build composite leg halt metadata (dependent composites inherit earliest halt of dependencies)
    def _compose_halt(dep_legs: Sequence[str]) -> dict[str, Any]:
        halted_deps = [halt_info[d] for d in dep_legs if halt_info[d]["halted"]]
        if not halted_deps:
            valids = [halt_info[d]["valid_through"] for d in dep_legs if halt_info[d]["valid_through"] is not None]
            return {
                "halted": False,
                "halt_date": None,
                "halt_reason": None,
                "halt_codes": [],
                "valid_through": min(valids) if valids else None,
            }
        earliest = min(halted_deps, key=lambda x: str(x["halt_date"]))
        reasons = [str(d["halt_reason"]) for d in halted_deps if d["halt_date"] == earliest["halt_date"] and d["halt_reason"]]
        codes = sorted({c for d in halted_deps if d["halt_date"] == earliest["halt_date"] for c in d["halt_codes"]})
        valids = [halt_info[d]["valid_through"] for d in dep_legs if halt_info[d]["valid_through"] is not None]
        return {
            "halted": True,
            "halt_date": earliest["halt_date"],
            "halt_reason": "; ".join(reasons),
            "halt_codes": codes,
            "valid_through": min(valids) if valids else None,
        }

    long_leg_name = f"group_{n_groups}"
    short_leg_name = "group_1"
    comp_halt: dict[str, dict[str, Any]] = {
        "long": halt_info[long_leg_name],
        "short": halt_info[short_leg_name],
        "long_short": _compose_halt([long_leg_name, short_leg_name]),
        "equal_weight": halt_info["equal_weight"],
        "long_excess": _compose_halt([long_leg_name, "equal_weight"] if benchmark_returns is None else [long_leg_name]),
    }

    any_halted = any(info["halted"] for info in halt_info.values())
    if any_halted:
        halted_desc = ", ".join(
            f"{leg}@{info['halt_date']}({info['halt_reason']})"
            for leg, info in halt_info.items()
            if info["halted"]
        )
        warnings.append(
            f"Unpriceable held securities halted NAV chains permanently from halt date onward "
            f"(no 0-fill, no renormalization, no auto-revival): {halted_desc}"
        )

    has_holding_days = len(daily_df) > 1
    eval_df = daily_df.iloc[1:] if has_holding_days else daily_df.iloc[0:0]
    day0 = daily_df.iloc[0]

    group_rows: list[dict[str, Any]] = []
    ann_gross_list: list[float] = []
    ann_net_list: list[float] = []
    leg_status: dict[str, dict[str, Any]] = {}

    for g in range(1, n_groups + 1):
        leg_name = f"group_{g}"
        h_info = halt_info[leg_name]
        gs = _perf_stats(
            eval_df[f"group_{g}_gross"],
            initial_return=float(day0[f"group_{g}_gross"]),
            halted=h_info["halted"],
            halt_date=h_info["halt_date"],
            halt_reason=h_info["halt_reason"],
            halt_codes=h_info["halt_codes"],
            valid_through=h_info["valid_through"],
        )
        ns = _perf_stats(
            eval_df[f"group_{g}_net"],
            initial_return=float(day0[f"group_{g}_net"]),
            halted=h_info["halted"],
            halt_date=h_info["halt_date"],
            halt_reason=h_info["halt_reason"],
            halt_codes=h_info["halt_codes"],
            valid_through=h_info["valid_through"],
        )
        leg_status[leg_name] = {
            "status": gs["status"],
            "is_complete": gs["is_complete"],
            "halted": h_info["halted"],
            "halt_date": h_info["halt_date"],
            "halt_reason": h_info["halt_reason"],
            "halt_codes": list(h_info["halt_codes"]),
            "valid_through": h_info["valid_through"],
            "valid_days": gs["n_days"],
        }

        rebal_to = daily_df.loc[daily_df["is_rebalance"], f"group_{g}_turnover"].dropna()
        ongoing_to = rebal_to.iloc[1:] if len(rebal_to) > 1 else rebal_to
        mean_to = float(ongoing_to.mean()) if len(ongoing_to) else 0.0
        total_cost = float(daily_df[f"group_{g}_cost"].dropna().sum())

        ann_gross_list.append(gs["annual_return"] if gs["annual_return"] is not None else float("nan"))
        ann_net_list.append(ns["annual_return"] if ns["annual_return"] is not None else float("nan"))
        group_rows.append(
            {
                "group": g,
                "label": "Short (Bottom)" if g == 1 else ("Long (Top)" if g == n_groups else f"Group {g}"),
                "status": gs["status"],
                "is_complete": gs["is_complete"],
                "halt_date": h_info["halt_date"],
                "halt_reason": h_info["halt_reason"],
                "valid_through": h_info["valid_through"],
                "gross_total_return": gs["total_return"],
                "gross_annual_return": gs["annual_return"],
                "gross_annual_vol": gs["annual_volatility"],
                "gross_sharpe": gs["sharpe"],
                "gross_max_drawdown": gs["max_drawdown"],
                "net_total_return": ns["total_return"],
                "net_annual_return": ns["annual_return"],
                "net_annual_vol": ns["annual_volatility"],
                "net_sharpe": ns["sharpe"],
                "net_max_drawdown": ns["max_drawdown"],
                "pre_halt_gross_total_return": (
                    gs["pre_halt_history"]["total_return"] if h_info["halted"] else gs["total_return"]
                ),
                "pre_halt_net_total_return": (
                    ns["pre_halt_history"]["total_return"] if h_info["halted"] else ns["total_return"]
                ),
                "mean_rebalance_one_way_turnover": mean_to,
                "mean_rebalance_two_way_turnover": 2.0 * mean_to,
                "total_cost_drag": total_cost,
            }
        )
    group_summary = pd.DataFrame(group_rows)

    # Monotonicity (only defined when all groups are complete)
    idx_s = pd.Series(list(range(1, n_groups + 1)), dtype=float)
    g_ann_s = pd.Series(ann_gross_list, dtype=float)
    n_ann_s = pd.Series(ann_net_list, dtype=float)
    gross_mono = _exact_spearman(idx_s, g_ann_s) if g_ann_s.notna().all() and g_ann_s.nunique() >= 2 else None
    net_mono = _exact_spearman(idx_s, n_ann_s) if n_ann_s.notna().all() and n_ann_s.nunique() >= 2 else None

    def _step_stats(vals: list[float]) -> tuple[bool, float | None]:
        if any(not math.isfinite(v) for v in vals) or len(vals) < 2:
            return False, None
        steps = [vals[i + 1] > vals[i] for i in range(len(vals) - 1)]
        return all(steps), float(sum(steps) / len(steps))

    strict_g, step_g = _step_stats(ann_gross_list)
    strict_n, step_n = _step_stats(ann_net_list)

    all_groups_complete = all(not halt_info[f"group_{g}"]["halted"] for g in range(1, n_groups + 1))
    monotonicity = {
        "status": "complete" if all_groups_complete else "incomplete_unpriceable",
        "gross_spearman": gross_mono,
        "net_spearman": net_mono,
        "is_strictly_monotonic_gross": strict_g,
        "is_strictly_monotonic_net": strict_n,
        "step_consistency_gross": step_g,
        "step_consistency_net": step_n,
        "top_bottom_spread_gross_ann": (
            float(ann_gross_list[-1] - ann_gross_list[0])
            if math.isfinite(ann_gross_list[-1]) and math.isfinite(ann_gross_list[0])
            else None
        ),
        "top_bottom_spread_net_ann": (
            float(ann_net_list[-1] - ann_net_list[0])
            if math.isfinite(ann_net_list[-1]) and math.isfinite(ann_net_list[0])
            else None
        ),
    }

    def _leg_perf(col: str, init_col: str | None, h_meta: dict[str, Any]) -> dict[str, Any]:
        init_v = float(day0[init_col]) if init_col is not None else 0.0
        return _perf_stats(
            eval_df[col],
            initial_return=init_v,
            halted=h_meta["halted"],
            halt_date=h_meta["halt_date"],
            halt_reason=h_meta["halt_reason"],
            halt_codes=h_meta["halt_codes"],
            valid_through=h_meta["valid_through"],
        )

    bm_halt = halt_info["equal_weight"] if benchmark_returns is None else {
        "halted": False, "halt_date": None, "halt_reason": None, "halt_codes": [], "valid_through": sim_dates[-1]
    }
    portfolio_summary = {
        "long_gross": _leg_perf("long_gross", "long_gross", comp_halt["long"]),
        "long_net": _leg_perf("long_net", "long_net", comp_halt["long"]),
        "short_gross": _leg_perf("short_gross", "short_gross", comp_halt["short"]),
        "short_net": _leg_perf("short_net", "short_net", comp_halt["short"]),
        "long_short_gross": _leg_perf("long_short_gross", "long_short_gross", comp_halt["long_short"]),
        "long_short_net": _leg_perf("long_short_net", "long_short_net", comp_halt["long_short"]),
        "equal_weight_gross": _leg_perf("equal_weight_gross", "equal_weight_gross", comp_halt["equal_weight"]),
        "equal_weight_net": _leg_perf("equal_weight_net", "equal_weight_net", comp_halt["equal_weight"]),
        "benchmark": _leg_perf("benchmark_return", None, bm_halt),
        "long_excess_gross": _leg_perf("long_excess_gross", "long_gross", comp_halt["long_excess"]),
        "long_excess_net": _leg_perf("long_excess_net", "long_net", comp_halt["long_excess"]),
        "rebalance_count": int(len(rebal_df)),
        "valid_rebalance_count": int((rebal_df["status"] == "rebalanced").sum()) if not rebal_df.empty else 0,
        "unpriceable_event_count": int(len(unpriceable_df)),
    }

    for cname, ch in comp_halt.items():
        ref_stat = portfolio_summary[f"{cname}_gross"]
        leg_status[cname] = {
            "status": ref_stat["status"],
            "is_complete": ref_stat["is_complete"],
            "halted": ch["halted"],
            "halt_date": ch["halt_date"],
            "halt_reason": ch["halt_reason"],
            "halt_codes": list(ch["halt_codes"]),
            "valid_through": ch["valid_through"],
            "valid_days": ref_stat["n_days"],
        }

    overall_status = "incomplete_unpriceable" if any_halted else "complete"

    return QuantileBacktestResult(
        n_groups=n_groups,
        direction=direction,
        daily_returns=daily_df,
        rebalance_log=rebal_df,
        group_summary=group_summary,
        monotonicity=monotonicity,
        portfolio_summary=portfolio_summary,
        benchmark_info=benchmark_info,
        cost_model=cm.to_dict(),
        warnings=warnings,
        status=overall_status,
        unpriceable_events=unpriceable_df,
        leg_status=leg_status,
    )
