"""Legacy RankIC numerical parity comparison adapter (natural-calendar close-to-close)."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Sequence

import numpy as np
import pandas as pd

from .calendar import legacy_period_pairs, validate_calendar
from .contracts import DataContractError, is_a_share, iso_date, normalize_code
from .ic_stats import _exact_spearman, compute_ic_series


@dataclass
class LegacyParityResult:
    """Side-by-side numerical comparison between legacy RankIC and factor_lab_engine."""

    factor_name: str
    frequency: str
    pool: str
    period_comparison: pd.DataFrame
    legacy_summary: dict[str, Any]
    engine_summary: dict[str, Any]
    max_abs_diff: float | None
    matched_valid_periods: int
    all_close: bool


def _legacy_summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    valid = [r for r in rows if r["status"] == "valid"]
    values = np.array([r["rank_ic"] for r in valid], dtype=float)
    mean = float(values.mean()) if len(values) else None
    std = (0.0 if np.all(values == values[0]) else float(values.std(ddof=1))) if len(values) > 1 else None
    icir = float(mean / std) if std is not None and std > 0 else None
    if icir is not None and not math.isfinite(icir):
        icir = None
    counts = [r["n_valid"] for r in valid]
    return {
        "valid_periods": len(valid),
        "invalid_periods": sum(r["status"] == "invalid" for r in rows),
        "incomplete_periods": sum(r["status"] == "incomplete" for r in rows),
        "mean_rank_ic": mean,
        "std_rank_ic": std,
        "icir": icir,
        "positive_fraction": float((values > 0).mean()) if len(values) else None,
        "min_valid_stocks": min(counts) if counts else None,
        "mean_valid_stocks": float(np.mean(counts)) if counts else None,
        "max_valid_stocks": max(counts) if counts else None,
    }


def run_legacy_rankic_comparison(
    factor_wide: pd.DataFrame,
    price_wide: pd.DataFrame,
    listed_wide: pd.DataFrame,
    calendar: Sequence[str],
    *,
    factor_name: str,
    start: str,
    end: str,
    frequency: str,
    pool: str = "all_a",
    codes: Sequence[str] = (),
    min_stocks: int = 20,
    calendar_through: str | None = None,
    price_through: str | None = None,
    authorized_codes: Sequence[str] | None = None,
    atol: float = 1e-12,
) -> LegacyParityResult:
    """Compare legacy natural-calendar RankIC against factor_lab_engine on identical period pairs."""
    if pool not in ("all_a", "custom"):
        raise DataContractError("pool must be 'all_a' or 'custom'")
    cal = validate_calendar(calendar)
    cal_through = iso_date(calendar_through) if calendar_through is not None else cal[-1]
    prc_through = iso_date(price_through) if price_through is not None else cal[-1]

    norm_codes = tuple(sorted(set(normalize_code(c) for c in codes)))
    if pool == "custom" and not norm_codes:
        raise DataContractError("codes are required when pool='custom'")
    if pool == "custom" and any(not is_a_share(c) for c in norm_codes):
        raise DataContractError("custom pool accepts A-share stock codes only")

    pairs = legacy_period_pairs(cal, start, end, frequency, cal_through)
    all_codes = sorted(set(price_wide.columns) | set(listed_wide.columns) | set(factor_wide.columns) | set(norm_codes))
    auth_set = (
        {normalize_code(c) for c in authorized_codes}
        if authorized_codes is not None
        else set(all_codes)
    )

    # 1. Exact legacy RankIC reference computation
    legacy_rows: list[dict[str, Any]] = []
    sched_rows: list[dict[str, Any]] = []
    for obs, exit_d in pairs:
        is_mature = exit_d is not None and exit_d <= prc_through
        sched_rows.append(
            {
                "signal_date": obs,
                "entry_date": obs,
                "return_end_date": exit_d,
                "horizon": 1,
                "is_mature": is_mature,
                "status": "ready" if is_mature else "incomplete",
                "reason": "" if is_mature else "exit_not_available",
            }
        )
        row: dict[str, Any] = {
            "observation_date": obs,
            "exit_date": exit_d,
            "status": "invalid",
            "reason": "",
            "n_valid": 0,
            "rank_ic": None,
        }
        if not is_mature:
            row["status"] = "incomplete"
            row["reason"] = "exit_not_available"
            legacy_rows.append(row)
            continue

        if pool == "all_a":
            listed = listed_wide.loc[obs] if obs in listed_wide.index else pd.Series(dtype=float)
            pool_codes = sorted(c for c, val in listed.items() if val == 1.0 and is_a_share(c))
        else:
            pool_codes = list(norm_codes)
        permitted = [c for c in pool_codes if c in auth_set]

        fac = factor_wide.loc[obs].reindex(permitted) if obs in factor_wide.index else pd.Series(np.nan, index=permitted)
        buy = price_wide.loc[obs].reindex(permitted) if obs in price_wide.index else pd.Series(np.nan, index=permitted)
        sell = price_wide.loc[exit_d].reindex(permitted) if exit_d in price_wide.index else pd.Series(np.nan, index=permitted)

        good_f = np.isfinite(fac.to_numpy(dtype=float))
        with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
            ret = sell.to_numpy(dtype=float) / buy.to_numpy(dtype=float) - 1.0
        good_p = (
            np.isfinite(buy.to_numpy(dtype=float))
            & (buy.to_numpy(dtype=float) > 0.0)
            & np.isfinite(sell.to_numpy(dtype=float))
            & (sell.to_numpy(dtype=float) > 0.0)
            & np.isfinite(ret)
        )
        sel = good_f & good_p
        frame = pd.DataFrame({"value": fac.to_numpy(dtype=float)[sel], "forward_return": ret[sel]})
        row["n_valid"] = len(frame)
        if len(frame) < min_stocks:
            row["reason"] = "insufficient_stocks"
        elif frame["value"].nunique() < 2 or frame["forward_return"].nunique() < 2:
            row["reason"] = "constant_vector"
        else:
            ic = _exact_spearman(frame["value"], frame["forward_return"])
            if ic is not None:
                row["status"] = "valid"
                row["rank_ic"] = ic
            else:
                row["reason"] = "undefined_correlation"
        legacy_rows.append(row)

    # 2. Engine IC series on the exact same schedule
    schedule_df = pd.DataFrame(
        sched_rows,
        columns=["signal_date", "entry_date", "return_end_date", "horizon", "is_mature", "status", "reason"],
    )
    universe_mask = None
    if pool == "custom":
        idx = [p[0] for p in pairs]
        universe_mask = pd.DataFrame(True, index=idx, columns=list(norm_codes), dtype=bool)

    engine_df = compute_ic_series(
        factor_wide,
        price_wide,
        listed_wide,
        cal,
        schedule_df,
        universe_mask=universe_mask,
        min_stocks=min_stocks,
        authorized_codes=sorted(auth_set),
        intersect_custom_with_listed=False,
        check_exit_listed=False,
    )

    comp_rows: list[dict[str, Any]] = []
    diffs: list[float] = []
    status_match = True
    for leg, eng in zip(legacy_rows, engine_df.to_dict(orient="records")):
        l_ic = leg["rank_ic"]
        e_ic = eng["rank_ic"]
        if leg["status"] != eng["status"] or leg["n_valid"] != eng["n_valid"]:
            status_match = False
        diff = abs(float(l_ic) - float(e_ic)) if (l_ic is not None and e_ic is not None) else None
        if diff is not None:
            diffs.append(diff)
        comp_rows.append(
            {
                "signal_date": leg["observation_date"],
                "return_end_date": leg["exit_date"],
                "legacy_status": leg["status"],
                "engine_status": eng["status"],
                "legacy_n_valid": leg["n_valid"],
                "engine_n_valid": eng["n_valid"],
                "legacy_rank_ic": l_ic,
                "engine_rank_ic": e_ic,
                "abs_diff": diff,
            }
        )

    comp_df = pd.DataFrame(comp_rows)
    legacy_summary = _legacy_summarize(legacy_rows)
    engine_summary = _legacy_summarize(engine_df.to_dict(orient="records"))
    max_diff = max(diffs) if diffs else None
    all_close = status_match and (max_diff is None or max_diff <= atol)

    return LegacyParityResult(
        factor_name=factor_name,
        frequency=frequency,
        pool=pool,
        period_comparison=comp_df,
        legacy_summary=legacy_summary,
        engine_summary=engine_summary,
        max_abs_diff=max_diff,
        matched_valid_periods=len(diffs),
        all_close=all_close,
    )
