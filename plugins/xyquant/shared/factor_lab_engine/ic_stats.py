"""Cross-sectional IC, overlap-robust HAC significance, IC decay, stability, and autocorrelation."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Sequence

import numpy as np
import pandas as pd

from .calendar import build_horizon_schedule
from .contracts import DataContractError, is_a_share

_OBS_FREQ_TRADING_STEP = {
    "daily": 1,
    "weekly": 5,
    "monthly": 21,
    "quarterly": 63,
}


def _betacf(a: float, b: float, x: float) -> float:
    """Lentz continued fraction for regularized incomplete beta I_x(a, b)."""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-30

    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _reg_inc_beta(x: float, a: float, b: float) -> float:
    """Regularized incomplete beta function I_x(a, b) for x in [0, 1]."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def student_t_two_sided_pvalue(t_stat: float, df: int) -> float:
    """Exact two-sided p-value for Student-t distribution without scipy."""
    if not math.isfinite(t_stat) or df < 1:
        return float("nan")
    if t_stat == 0.0:
        return 1.0
    x = float(df) / (float(df) + float(t_stat) * float(t_stat))
    p = _reg_inc_beta(x, 0.5 * df, 0.5)
    return float(max(0.0, min(1.0, p)))


def newey_west_tstat(values: Sequence[float] | np.ndarray, *, max_lag: int | None = None) -> dict[str, Any]:
    """Compute Newey-West HAC t-statistic & p-value (Bartlett kernel) alongside naive t-stat.

    Uses finite-sample factor T/(T-1) so that max_lag=0 matches naive Student-t exactly.
    """
    arr = np.asarray(values, dtype=float)
    arr = arr[np.isfinite(arr)]
    n = int(len(arr))
    if n == 0:
        return {
            "n_obs": 0,
            "mean": None,
            "naive_se": None,
            "naive_tstat": None,
            "naive_pvalue": None,
            "nw_se": None,
            "nw_tstat": None,
            "nw_pvalue": None,
            "lag_used": 0,
        }

    mean_val = float(arr.mean())
    if n < 2:
        return {
            "n_obs": n,
            "mean": mean_val,
            "naive_se": None,
            "naive_tstat": None,
            "naive_pvalue": None,
            "nw_se": None,
            "nw_tstat": None,
            "nw_pvalue": None,
            "lag_used": 0,
        }

    if np.all(arr == arr[0]):
        return {
            "n_obs": n,
            "mean": mean_val,
            "naive_se": 0.0,
            "naive_tstat": None,
            "naive_pvalue": None,
            "nw_se": 0.0,
            "nw_tstat": None,
            "nw_pvalue": None,
            "lag_used": 0 if max_lag is None else min(max_lag, max(0, n - 2)),
        }

    std_val = float(arr.std(ddof=1))
    naive_se = std_val / math.sqrt(n)
    naive_t = mean_val / naive_se if naive_se > 0.0 else None
    naive_p = student_t_two_sided_pvalue(naive_t, n - 1) if naive_t is not None else None

    if max_lag is None:
        # Newey-West (1994) automatic plug-in rule floor(4 * (T/100)^(2/9))
        req_lag = int(math.floor(4.0 * ((n / 100.0) ** (2.0 / 9.0))))
    else:
        req_lag = max(0, int(max_lag))
    lag = min(req_lag, max(0, n - 2))

    d = arr - mean_val
    gamma_0 = float(np.dot(d, d)) / n
    lrv = gamma_0
    for k in range(1, lag + 1):
        weight = 1.0 - k / (lag + 1.0)
        gamma_k = float(np.dot(d[k:], d[:-k])) / n
        lrv += 2.0 * weight * gamma_k

    # Finite-sample adjustment T / (T - 1); clamp tiny numerical negatives to 0
    lrv_adj = max(0.0, lrv * (n / (n - 1.0)))
    nw_se = math.sqrt(lrv_adj / n) if lrv_adj > 0.0 else 0.0
    nw_t = (mean_val / nw_se) if nw_se > 0.0 else None
    nw_p = student_t_two_sided_pvalue(nw_t, n - 1) if nw_t is not None else None

    return {
        "n_obs": n,
        "mean": mean_val,
        "naive_se": naive_se,
        "naive_tstat": naive_t,
        "naive_pvalue": naive_p,
        "nw_se": nw_se,
        "nw_tstat": nw_t,
        "nw_pvalue": nw_p,
        "lag_used": lag,
    }


def _exact_spearman(x: pd.Series, y: pd.Series) -> float | None:
    """Average-rank Spearman correlation preserving exact +/-1 identities (legacy parity)."""
    xr = x.rank(method="average")
    yr = y.rank(method="average")
    n = len(xr)
    if np.array_equal(xr.to_numpy(dtype=float), yr.to_numpy(dtype=float)):
        return 1.0
    if np.array_equal(xr.to_numpy(dtype=float) + yr.to_numpy(dtype=float), np.full(n, n + 1.0)):
        return -1.0
    corr = float(xr.corr(yr))
    if not math.isfinite(corr):
        return None
    return max(-1.0, min(1.0, corr))


def _exact_pearson(x: pd.Series, y: pd.Series) -> float | None:
    corr = float(x.corr(y))
    if not math.isfinite(corr):
        return None
    return max(-1.0, min(1.0, corr))


def compute_cross_section_ic(
    factor_s: pd.Series,
    return_s: pd.Series,
    *,
    min_stocks: int = 20,
) -> dict[str, Any]:
    """Compute RankIC (Spearman) and Pearson IC for a single cross-section."""
    aligned = pd.DataFrame(
        {
            "value": pd.to_numeric(factor_s, errors="coerce").astype(float),
            "forward_return": pd.to_numeric(return_s, errors="coerce").astype(float),
        }
    )
    good = np.isfinite(aligned["value"].to_numpy(dtype=float)) & np.isfinite(
        aligned["forward_return"].to_numpy(dtype=float)
    )
    frame = aligned.loc[good]
    n_valid = int(len(frame))

    if n_valid < min_stocks:
        return {
            "status": "invalid",
            "reason": "insufficient_stocks",
            "n_valid": n_valid,
            "rank_ic": None,
            "pearson_ic": None,
        }
    if frame["value"].nunique() < 2 or frame["forward_return"].nunique() < 2:
        return {
            "status": "invalid",
            "reason": "constant_vector",
            "n_valid": n_valid,
            "rank_ic": None,
            "pearson_ic": None,
        }

    rank_ic = _exact_spearman(frame["value"], frame["forward_return"])
    pearson_ic = _exact_pearson(frame["value"], frame["forward_return"])
    if rank_ic is None:
        return {
            "status": "invalid",
            "reason": "undefined_correlation",
            "n_valid": n_valid,
            "rank_ic": None,
            "pearson_ic": pearson_ic,
        }
    return {
        "status": "valid",
        "reason": "",
        "n_valid": n_valid,
        "rank_ic": rank_ic,
        "pearson_ic": pearson_ic,
    }


def _resolve_pool_codes(
    signal_date: str,
    listed_wide: pd.DataFrame,
    all_codes: list[str],
    universe_mask: pd.DataFrame | None,
    authorized_set: set[str] | None,
    *,
    intersect_custom_with_listed: bool = True,
) -> tuple[list[str], int, int]:
    """Return (permitted_codes, n_pool, unknown_universe_count) strictly at signal_date."""
    listed = (
        listed_wide.loc[signal_date]
        if signal_date in listed_wide.index
        else pd.Series(np.nan, index=all_codes, dtype=float)
    )
    if universe_mask is not None:
        if signal_date in universe_mask.index:
            row = universe_mask.loc[signal_date]
            raw_pool = sorted(c for c in row.index if bool(row[c]) and not pd.isna(row[c]))
        else:
            raw_pool = []
        if intersect_custom_with_listed and raw_pool:
            membership = listed.reindex(raw_pool)
            unknown_u = int((~np.isfinite(membership.to_numpy(dtype=float))).sum())
            pool = [c for c in raw_pool if np.isfinite(membership[c]) and float(membership[c]) == 1.0]
        else:
            unknown_u = 0
            pool = raw_pool
    else:
        auth_a = sorted(c for c in (authorized_set if authorized_set is not None else all_codes) if is_a_share(c))
        membership = listed.reindex(auth_a)
        unknown_u = int((~np.isfinite(membership.to_numpy(dtype=float))).sum())
        pool = sorted(c for c, val in listed.items() if val == 1.0 and is_a_share(c))

    n_pool = len(pool)
    if authorized_set is not None:
        permitted = [c for c in pool if c in authorized_set]
    else:
        permitted = pool
    return permitted, n_pool, unknown_u


def compute_ic_series(
    factor_wide: pd.DataFrame,
    price_wide: pd.DataFrame,
    listed_wide: pd.DataFrame,
    calendar: Sequence[str],
    schedule: pd.DataFrame,
    *,
    universe_mask: pd.DataFrame | None = None,
    min_stocks: int = 20,
    authorized_codes: Sequence[str] | None = None,
    intersect_custom_with_listed: bool = True,
    check_exit_listed: bool = True,
) -> pd.DataFrame:
    """Compute per-period RankIC, Pearson IC, sample counts, undeterminable exits, and return endpoints."""
    all_codes = sorted(set(price_wide.columns) | set(listed_wide.columns) | set(factor_wide.columns))
    authorized_set = set(authorized_codes) if authorized_codes is not None else None
    rows: list[dict[str, Any]] = []

    for sched in schedule.itertuples(index=False):
        sig = sched.signal_date
        entry_d = sched.entry_date
        exit_d = sched.return_end_date
        horizon = int(sched.horizon)
        is_mature = bool(sched.is_mature)

        base_row: dict[str, Any] = {
            "signal_date": sig,
            "entry_date": entry_d,
            "return_end_date": exit_d,
            "horizon": horizon,
            "is_mature": is_mature,
            "status": "invalid",
            "reason": "",
            "n_pool": 0,
            "n_valid": 0,
            "n_excluded_authorization": 0,
            "n_missing_factor": 0,
            "n_missing_price": 0,
            "n_undeterminable_return": 0,
            "n_exit_delisted": 0,
            "n_exit_unknown_listed": 0,
            "unknown_universe": 0,
            "coverage": 0.0,
            "rank_ic": None,
            "pearson_ic": None,
        }

        if not is_mature:
            base_row["status"] = "incomplete"
            base_row["reason"] = sched.reason or "exit_not_available"
            rows.append(base_row)
            continue

        permitted, n_pool, unknown_u = _resolve_pool_codes(
            sig,
            listed_wide,
            all_codes,
            universe_mask,
            authorized_set,
            intersect_custom_with_listed=intersect_custom_with_listed,
        )
        base_row["n_pool"] = n_pool
        base_row["unknown_universe"] = unknown_u
        base_row["n_excluded_authorization"] = n_pool - len(permitted)

        if not permitted:
            base_row["reason"] = "insufficient_stocks"
            rows.append(base_row)
            continue

        fac_s = (
            factor_wide.loc[sig].reindex(permitted)
            if sig in factor_wide.index
            else pd.Series(np.nan, index=permitted, dtype=float)
        )
        buy_s = (
            price_wide.loc[entry_d].reindex(permitted)
            if entry_d in price_wide.index
            else pd.Series(np.nan, index=permitted, dtype=float)
        )
        sell_s = (
            price_wide.loc[exit_d].reindex(permitted)
            if exit_d in price_wide.index
            else pd.Series(np.nan, index=permitted, dtype=float)
        )

        fac_arr = pd.to_numeric(fac_s, errors="coerce").to_numpy(dtype=float)
        buy_arr = pd.to_numeric(buy_s, errors="coerce").to_numpy(dtype=float)
        sell_arr = pd.to_numeric(sell_s, errors="coerce").to_numpy(dtype=float)

        good_factor = np.isfinite(fac_arr)
        base_row["n_missing_factor"] = int((~good_factor).sum())

        with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
            ret_arr = sell_arr / buy_arr - 1.0
        good_price = (
            np.isfinite(buy_arr)
            & (buy_arr > 0.0)
            & np.isfinite(sell_arr)
            & (sell_arr > 0.0)
            & np.isfinite(ret_arr)
        )
        base_row["n_missing_price"] = int((good_factor & ~good_price).sum())

        if check_exit_listed:
            exit_lst_s = (
                listed_wide.loc[exit_d].reindex(permitted)
                if exit_d in listed_wide.index
                else pd.Series(np.nan, index=permitted, dtype=float)
            )
            exit_lst_arr = pd.to_numeric(exit_lst_s, errors="coerce").to_numpy(dtype=float)
            exit_delisted = np.isfinite(exit_lst_arr) & (exit_lst_arr == 0.0)
            exit_unknown = ~np.isfinite(exit_lst_arr)
            exit_not_listed = exit_delisted | exit_unknown
            base_row["n_exit_delisted"] = int((good_factor & good_price & exit_delisted).sum())
            base_row["n_exit_unknown_listed"] = int((good_factor & good_price & exit_unknown).sum())
            base_row["n_undeterminable_return"] = int((good_factor & good_price & exit_not_listed).sum())
            selected = good_factor & good_price & ~exit_not_listed
        else:
            selected = good_factor & good_price

        ret_series = pd.Series(np.where(selected, ret_arr, np.nan), index=permitted, dtype=float)
        fac_series = pd.Series(np.where(selected, fac_arr, np.nan), index=permitted, dtype=float)

        ic_res = compute_cross_section_ic(fac_series, ret_series, min_stocks=min_stocks)
        base_row["n_valid"] = ic_res["n_valid"]
        base_row["coverage"] = float(ic_res["n_valid"] / n_pool) if n_pool > 0 else 0.0
        base_row["status"] = ic_res["status"]
        base_row["reason"] = ic_res["reason"]
        base_row["rank_ic"] = ic_res["rank_ic"]
        base_row["pearson_ic"] = ic_res["pearson_ic"]
        rows.append(base_row)

    columns = [
        "signal_date",
        "entry_date",
        "return_end_date",
        "horizon",
        "is_mature",
        "status",
        "reason",
        "n_pool",
        "n_valid",
        "n_excluded_authorization",
        "n_missing_factor",
        "n_missing_price",
        "n_undeterminable_return",
        "n_exit_delisted",
        "n_exit_unknown_listed",
        "unknown_universe",
        "coverage",
        "rank_ic",
        "pearson_ic",
    ]
    return pd.DataFrame(rows, columns=columns)


@dataclass
class ICAnalysisResult:
    """Structured IC analysis output for a single horizon."""

    horizon: int
    period_df: pd.DataFrame
    summary: dict[str, Any]
    cumulative_ic: pd.DataFrame
    rolling_ic: pd.DataFrame
    yearly_stability: pd.DataFrame
    recent_stability: dict[str, Any]


def _series_stats(values: np.ndarray) -> tuple[float | None, float | None, float | None, float | None]:
    if len(values) == 0:
        return None, None, None, None
    mean_v = float(values.mean())
    std_v = (0.0 if np.all(values == values[0]) else float(values.std(ddof=1))) if len(values) > 1 else None
    icir = float(mean_v / std_v) if (std_v is not None and std_v > 0.0) else None
    if icir is not None and not math.isfinite(icir):
        icir = None
    pos = float((values > 0.0).mean())
    return mean_v, std_v, icir, pos


def default_overlap_lag(horizon: int, obs_freq: str = "daily") -> int:
    """Fallback fixed-step overlap lag when date windows are unavailable."""
    step = _OBS_FREQ_TRADING_STEP.get(obs_freq, 1)
    return max(0, math.ceil(horizon / step) - 1)


def compute_actual_overlap_lag(period_df: pd.DataFrame) -> int:
    """Compute exact maximum HAC overlap lag from actual valid (entry_date, return_end_date) windows.

    Two ordered periods i < j overlap iff entry_date[j] < return_end_date[i].
    Naturally handles holiday-shortened weeks/months (e.g., National Day / Spring Festival).
    """
    if period_df.empty or "entry_date" not in period_df.columns or "return_end_date" not in period_df.columns:
        return 0
    valid = period_df.loc[period_df["status"] == "valid"] if "status" in period_df.columns else period_df
    valid = valid.dropna(subset=["entry_date", "return_end_date"])
    if len(valid) < 2:
        return 0
    entries = valid["entry_date"].astype(str).tolist()
    exits = valid["return_end_date"].astype(str).tolist()
    n = len(entries)
    max_lag = 0
    for i in range(n):
        exit_i = exits[i]
        j = i + 1
        while j < n and entries[j] < exit_i:
            if (j - i) > max_lag:
                max_lag = j - i
            j += 1
    return max_lag


def summarize_ic_series(
    period_df: pd.DataFrame,
    *,
    horizon: int = 1,
    obs_freq: str = "daily",
    overlap_lag: int | None = None,
    rolling_window: int = 20,
    recent_window: int = 20,
) -> ICAnalysisResult:
    """Aggregate per-period IC into summary stats, HAC t-stat, cumulative/rolling/yearly/recent stability."""
    valid_df = period_df.loc[period_df["status"] == "valid"].copy()
    invalid_count = int((period_df["status"] == "invalid").sum()) if not period_df.empty else 0
    immature_count = int((period_df["status"] == "incomplete").sum()) if not period_df.empty else 0

    rank_vals = valid_df["rank_ic"].to_numpy(dtype=float) if not valid_df.empty else np.array([], dtype=float)
    pearson_raw = (
        pd.to_numeric(valid_df["pearson_ic"], errors="coerce").to_numpy(dtype=float)
        if not valid_df.empty
        else np.array([], dtype=float)
    )
    pearson_vals = pearson_raw[np.isfinite(pearson_raw)]

    r_mean, r_std, r_icir, r_pos = _series_stats(rank_vals)
    p_mean, p_std, p_icir, p_pos = _series_stats(pearson_vals)

    if overlap_lag is None:
        if not valid_df.empty and "entry_date" in valid_df.columns and "return_end_date" in valid_df.columns:
            lag_target = compute_actual_overlap_lag(valid_df)
        else:
            lag_target = default_overlap_lag(horizon, obs_freq)
    else:
        lag_target = overlap_lag
    hac = newey_west_tstat(rank_vals, max_lag=lag_target)

    counts = valid_df["n_valid"].to_numpy(dtype=int) if not valid_df.empty else np.array([], dtype=int)
    covs = valid_df["coverage"].to_numpy(dtype=float) if not valid_df.empty else np.array([], dtype=float)
    total_undet = (
        int(period_df["n_undeterminable_return"].sum())
        if (not period_df.empty and "n_undeterminable_return" in period_df.columns)
        else 0
    )

    summary = {
        "horizon": int(horizon),
        "total_periods": int(len(period_df)),
        "valid_periods": int(len(valid_df)),
        "invalid_periods": invalid_count,
        "immature_periods": immature_count,
        "total_undeterminable_return_obs": total_undet,
        "mean_rank_ic": r_mean,
        "std_rank_ic": r_std,
        "rank_icir": r_icir,
        "rank_positive_ratio": r_pos,
        "mean_pearson_ic": p_mean,
        "std_pearson_ic": p_std,
        "pearson_icir": p_icir,
        "pearson_positive_ratio": p_pos,
        "nw_se": hac["nw_se"],
        "nw_tstat": hac["nw_tstat"],
        "nw_pvalue": hac["nw_pvalue"],
        "naive_tstat": hac["naive_tstat"],
        "naive_pvalue": hac["naive_pvalue"],
        "nw_lag": hac["lag_used"],
        "min_valid_stocks": int(counts.min()) if len(counts) else None,
        "mean_valid_stocks": float(counts.mean()) if len(counts) else None,
        "max_valid_stocks": int(counts.max()) if len(counts) else None,
        "mean_coverage": float(covs.mean()) if len(covs) else None,
    }

    # Cumulative IC
    if not valid_df.empty:
        cum_df = valid_df[["signal_date", "return_end_date", "rank_ic", "pearson_ic"]].copy()
        cum_df["cum_rank_ic"] = cum_df["rank_ic"].astype(float).cumsum()
        cum_df["cum_pearson_ic"] = pd.to_numeric(cum_df["pearson_ic"], errors="coerce").fillna(0.0).cumsum()
    else:
        cum_df = pd.DataFrame(
            columns=["signal_date", "return_end_date", "rank_ic", "pearson_ic", "cum_rank_ic", "cum_pearson_ic"]
        )

    # Rolling IC
    if not valid_df.empty:
        roll_df = valid_df[["signal_date", "return_end_date"]].copy()
        r_ser = valid_df["rank_ic"].astype(float)
        roll_mean = r_ser.rolling(rolling_window, min_periods=rolling_window).mean()
        roll_std = r_ser.rolling(rolling_window, min_periods=rolling_window).std(ddof=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            roll_icir = roll_mean / roll_std.replace(0.0, np.nan)
        roll_df["rolling_rank_ic"] = roll_mean
        roll_df["rolling_rank_ic_std"] = roll_std
        roll_df["rolling_rank_icir"] = roll_icir
        roll_df["rolling_positive_ratio"] = (r_ser > 0.0).astype(float).rolling(
            rolling_window, min_periods=rolling_window
        ).mean()
    else:
        roll_df = pd.DataFrame(
            columns=[
                "signal_date",
                "return_end_date",
                "rolling_rank_ic",
                "rolling_rank_ic_std",
                "rolling_rank_icir",
                "rolling_positive_ratio",
            ]
        )

    # Yearly breakdown
    yearly_rows: list[dict[str, Any]] = []
    if not period_df.empty:
        tmp = period_df.copy()
        tmp["_year"] = tmp["signal_date"].str.slice(0, 4)
        for yr, grp in tmp.groupby("_year", sort=True):
            v = grp.loc[grp["status"] == "valid"]
            rv = v["rank_ic"].to_numpy(dtype=float) if not v.empty else np.array([], dtype=float)
            pv_raw = pd.to_numeric(v["pearson_ic"], errors="coerce").to_numpy(dtype=float) if not v.empty else np.array([], dtype=float)
            pv = pv_raw[np.isfinite(pv_raw)]
            ym, ys, yicir, ypos = _series_stats(rv)
            pm, _, picir, _ = _series_stats(pv)
            yearly_rows.append(
                {
                    "year": str(yr),
                    "total_periods": int(len(grp)),
                    "valid_periods": int(len(v)),
                    "invalid_periods": int((grp["status"] == "invalid").sum()),
                    "immature_periods": int((grp["status"] == "incomplete").sum()),
                    "mean_rank_ic": ym,
                    "std_rank_ic": ys,
                    "rank_icir": yicir,
                    "rank_positive_ratio": ypos,
                    "mean_pearson_ic": pm,
                    "pearson_icir": picir,
                    "mean_valid_stocks": float(v["n_valid"].mean()) if not v.empty else None,
                }
            )
    yearly_df = pd.DataFrame(
        yearly_rows,
        columns=[
            "year",
            "total_periods",
            "valid_periods",
            "invalid_periods",
            "immature_periods",
            "mean_rank_ic",
            "std_rank_ic",
            "rank_icir",
            "rank_positive_ratio",
            "mean_pearson_ic",
            "pearson_icir",
            "mean_valid_stocks",
        ],
    )

    # Recent stability window
    if not valid_df.empty:
        rec = valid_df.tail(recent_window)
        rec_r = rec["rank_ic"].to_numpy(dtype=float)
        rec_p_raw = pd.to_numeric(rec["pearson_ic"], errors="coerce").to_numpy(dtype=float)
        rec_p = rec_p_raw[np.isfinite(rec_p_raw)]
        rm, rs, ricir, rpos = _series_stats(rec_r)
        pm, _, picir, _ = _series_stats(rec_p)
        recent_stability = {
            "window_requested": int(recent_window),
            "window_actual": int(len(rec)),
            "start_date": str(rec["signal_date"].iloc[0]),
            "end_date": str(rec["signal_date"].iloc[-1]),
            "mean_rank_ic": rm,
            "std_rank_ic": rs,
            "rank_icir": ricir,
            "rank_positive_ratio": rpos,
            "mean_pearson_ic": pm,
            "pearson_icir": picir,
        }
    else:
        recent_stability = {
            "window_requested": int(recent_window),
            "window_actual": 0,
            "start_date": None,
            "end_date": None,
            "mean_rank_ic": None,
            "std_rank_ic": None,
            "rank_icir": None,
            "rank_positive_ratio": None,
            "mean_pearson_ic": None,
            "pearson_icir": None,
        }

    return ICAnalysisResult(
        horizon=int(horizon),
        period_df=period_df,
        summary=summary,
        cumulative_ic=cum_df,
        rolling_ic=roll_df,
        yearly_stability=yearly_df,
        recent_stability=recent_stability,
    )


def compute_ic_decay(
    factor_wide: pd.DataFrame,
    price_wide: pd.DataFrame,
    listed_wide: pd.DataFrame,
    calendar: Sequence[str],
    obs_dates: Sequence[str],
    horizons: Sequence[int],
    *,
    obs_freq: str = "daily",
    price_through: str | None = None,
    execution_mode: str = "close_to_close",
    universe_mask: pd.DataFrame | None = None,
    min_stocks: int = 20,
    authorized_codes: Sequence[str] | None = None,
    overlap_lag: int | None = None,
    rolling_window: int = 20,
    recent_window: int = 20,
) -> tuple[dict[int, ICAnalysisResult], pd.DataFrame]:
    """Compute multi-horizon IC analysis and build an IC decay summary table."""
    by_horizon: dict[int, ICAnalysisResult] = {}
    decay_rows: list[dict[str, Any]] = []

    for h in horizons:
        sched = build_horizon_schedule(
            calendar,
            obs_dates,
            h,
            price_through=price_through,
            execution_mode=execution_mode,
        )
        period_df = compute_ic_series(
            factor_wide,
            price_wide,
            listed_wide,
            calendar,
            sched,
            universe_mask=universe_mask,
            min_stocks=min_stocks,
            authorized_codes=authorized_codes,
        )
        res = summarize_ic_series(
            period_df,
            horizon=h,
            obs_freq=obs_freq,
            overlap_lag=overlap_lag,
            rolling_window=rolling_window,
            recent_window=recent_window,
        )
        by_horizon[int(h)] = res
        decay_rows.append(dict(res.summary))

    decay_df = pd.DataFrame(decay_rows)
    return by_horizon, decay_df


@dataclass
class AutocorrResult:
    """Cross-sectional factor autocorrelation across observation steps."""

    period_df: pd.DataFrame
    summary_df: pd.DataFrame


def compute_factor_autocorrelation(
    factor_wide: pd.DataFrame,
    obs_dates: Sequence[str],
    *,
    lags: Sequence[int] = (1, 5, 20),
    universe_mask: pd.DataFrame | None = None,
    min_stocks: int = 20,
) -> AutocorrResult:
    """Compute cross-sectional rank and Pearson autocorrelation of factor values."""
    dates = list(obs_dates)
    period_rows: list[dict[str, Any]] = []

    for lag in lags:
        if type(lag) is not int or lag < 1:
            raise DataContractError("autocorrelation lags must be positive integers")
        for i in range(len(dates) - lag):
            d0 = dates[i]
            d1 = dates[i + lag]
            if d0 not in factor_wide.index or d1 not in factor_wide.index:
                period_rows.append(
                    {
                        "lag": lag,
                        "date_t": d0,
                        "date_t_plus_lag": d1,
                        "status": "invalid",
                        "reason": "missing_date",
                        "n_common": 0,
                        "rank_autocorr": None,
                        "pearson_autocorr": None,
                    }
                )
                continue

            s0 = factor_wide.loc[d0]
            s1 = factor_wide.loc[d1]
            if universe_mask is not None:
                m0 = universe_mask.loc[d0] if d0 in universe_mask.index else pd.Series(False, index=s0.index, dtype=bool)
                m1 = universe_mask.loc[d1] if d1 in universe_mask.index else pd.Series(False, index=s1.index, dtype=bool)
                keep = m0.reindex(s0.index, fill_value=False).astype(bool) & m1.reindex(s1.index, fill_value=False).astype(bool)
                s0 = s0.where(keep, np.nan)
                s1 = s1.where(keep, np.nan)

            res = compute_cross_section_ic(s0, s1, min_stocks=min_stocks)
            period_rows.append(
                {
                    "lag": lag,
                    "date_t": d0,
                    "date_t_plus_lag": d1,
                    "status": res["status"],
                    "reason": res["reason"],
                    "n_common": res["n_valid"],
                    "rank_autocorr": res["rank_ic"],
                    "pearson_autocorr": res["pearson_ic"],
                }
            )

    period_df = pd.DataFrame(
        period_rows,
        columns=[
            "lag",
            "date_t",
            "date_t_plus_lag",
            "status",
            "reason",
            "n_common",
            "rank_autocorr",
            "pearson_autocorr",
        ],
    )

    summary_rows: list[dict[str, Any]] = []
    for lag in lags:
        sub = period_df.loc[period_df["lag"] == lag]
        valid = sub.loc[sub["status"] == "valid"]
        r_vals = valid["rank_autocorr"].to_numpy(dtype=float) if not valid.empty else np.array([], dtype=float)
        p_raw = pd.to_numeric(valid["pearson_autocorr"], errors="coerce").to_numpy(dtype=float) if not valid.empty else np.array([], dtype=float)
        p_vals = p_raw[np.isfinite(p_raw)]
        summary_rows.append(
            {
                "lag": int(lag),
                "total_pairs": int(len(sub)),
                "valid_pairs": int(len(valid)),
                "mean_rank_autocorr": float(r_vals.mean()) if len(r_vals) else None,
                "std_rank_autocorr": float(r_vals.std(ddof=1)) if len(r_vals) > 1 else None,
                "mean_pearson_autocorr": float(p_vals.mean()) if len(p_vals) else None,
                "mean_n_common": float(valid["n_common"].mean()) if not valid.empty else None,
            }
        )
    summary_df = pd.DataFrame(
        summary_rows,
        columns=[
            "lag",
            "total_pairs",
            "valid_pairs",
            "mean_rank_autocorr",
            "std_rank_autocorr",
            "mean_pearson_autocorr",
            "mean_n_common",
        ],
    )
    return AutocorrResult(period_df=period_df, summary_df=summary_df)
