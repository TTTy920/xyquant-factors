"""Freeze-verified independent out-of-sample evaluation with composite benchmarks and coverage audit."""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from ..factor_lab_engine import (
    FactorLabEngine,
    SnapshotMeta,
    iso_date,
    validate_calendar,
    validate_factor_df,
)
from .contracts import (
    FrozenSelectionSpec,
    SelectionConfig,
    SelectionContractError,
    verify_frozen_spec,
)


def _standardize_cross_section(s: pd.Series, method: str, min_stocks: int) -> pd.Series:
    """Standardize a single date's cross-section strictly using only that date (zero lookahead)."""
    vals = pd.to_numeric(s, errors="coerce").astype(float)
    valid = np.isfinite(vals.to_numpy(dtype=float))
    if int(valid.sum()) < min_stocks:
        return pd.Series(np.nan, index=s.index, dtype=float)
    sub = vals.iloc[valid]
    if sub.nunique() < 2:
        return pd.Series(np.nan, index=s.index, dtype=float)
    if method == "rank_zscore":
        r = sub.rank(method="average")
        std = float(r.std(ddof=0))
        z = (r - float(r.mean())) / std if std > 0.0 else pd.Series(np.nan, index=sub.index)
    else:
        std = float(sub.std(ddof=0))
        z = (sub - float(sub.mean())) / std if std > 0.0 else pd.Series(np.nan, index=sub.index)
    out = pd.Series(np.nan, index=s.index, dtype=float)
    out.loc[z.index] = z
    return out


def build_composite_factor_df(
    factor_df: pd.DataFrame,
    factors: Sequence[str],
    directions: Mapping[str, int],
    weights: Mapping[str, float],
    *,
    composite_name: str,
    standardize_method: str = "rank_zscore",
    min_factor_availability: float = 0.5,
    min_stocks: int = 20,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build a directed, cross-sectionally standardized composite factor without silent 0-imputation.

    Stocks whose available factor weight sum < min_factor_availability are marked NaN and logged
    in coverage_log (no silent truncation or zero-imputation).
    """
    f_val = validate_factor_df(factor_df)
    sub = f_val.loc[f_val["factor"].isin(list(factors))]
    if sub.empty or not factors:
        empty_f = pd.DataFrame(columns=["date", "stock_code", "factor", "value"])
        empty_log = pd.DataFrame(
            columns=["date", "composite", "n_stocks_any_factor", "n_stocks_valid", "n_dropped_low_availability"]
        )
        return empty_f, empty_log

    # Build wide panels per factor
    panels: dict[str, pd.DataFrame] = {}
    all_dates: set[str] = set()
    all_codes: set[str] = set()
    for fname in factors:
        p = (
            sub.loc[sub["factor"] == fname]
            .pivot(index="date", columns="stock_code", values="value")
            .sort_index()
            .astype(float)
        )
        panels[fname] = p
        all_dates.update(p.index.tolist())
        all_codes.update(p.columns.tolist())

    dates_sorted = sorted(all_dates)
    codes_sorted = sorted(all_codes)
    out_rows: list[dict[str, Any]] = []
    log_rows: list[dict[str, Any]] = []

    for dt in dates_sorted:
        num = np.zeros(len(codes_sorted), dtype=float)
        den = np.zeros(len(codes_sorted), dtype=float)
        any_present = np.zeros(len(codes_sorted), dtype=bool)

        for fname in factors:
            w = float(weights[fname])
            d = float(directions[fname])
            p = panels[fname]
            if dt not in p.index:
                continue
            s = p.loc[dt].reindex(codes_sorted)
            z = _standardize_cross_section(s, standardize_method, min_stocks)
            arr = z.to_numpy(dtype=float)
            ok = np.isfinite(arr)
            any_present |= ok
            num[ok] += w * d * arr[ok]
            den[ok] += w

        meet = any_present & (den >= min_factor_availability - 1e-12) & (den > 0.0)
        n_any = int(any_present.sum())
        n_ok = int(meet.sum())
        log_rows.append(
            {
                "date": dt,
                "composite": composite_name,
                "n_stocks_any_factor": n_any,
                "n_stocks_valid": n_ok,
                "n_dropped_low_availability": n_any - n_ok,
            }
        )
        for idx, code in enumerate(codes_sorted):
            if meet[idx]:
                out_rows.append(
                    {
                        "date": dt,
                        "stock_code": code,
                        "factor": composite_name,
                        "value": float(num[idx] / den[idx]),
                    }
                )

    comp_df = pd.DataFrame(out_rows, columns=["date", "stock_code", "factor", "value"])
    log_df = pd.DataFrame(
        log_rows,
        columns=["date", "composite", "n_stocks_any_factor", "n_stocks_valid", "n_dropped_low_availability"],
    )
    return comp_df, log_df


@dataclass
class OOSEvaluationResult:
    """Independent out-of-sample evaluation of a FrozenSelectionSpec vs equal-weight & raw-all baselines."""

    status: str
    frozen_spec: FrozenSelectionSpec
    eval_range: tuple[str, str]
    selected_composite: dict[str, Any] | None
    equal_weight_composite: dict[str, Any] | None
    raw_all_composite: dict[str, Any] | None
    per_factor_oos: pd.DataFrame
    comparison_table: pd.DataFrame
    composite_coverage_log: pd.DataFrame
    warnings: list[str]


def _extract_comparison_row(label: str, payload: dict[str, Any] | None, q_groups: int) -> dict[str, Any]:
    if payload is None:
        return {
            "portfolio": label,
            "valid_periods": 0,
            "mean_rank_ic": None,
            "rank_icir": None,
            "rank_positive_ratio": None,
            "nw_tstat": None,
            "nw_pvalue": None,
            "long_net_total_return": None,
            "long_net_annual_return": None,
            "long_net_sharpe": None,
            "ls_net_total_return": None,
            "portfolio_status": "not_evaluated",
        }
    s = payload["ic_summary"]
    q_sum = payload["quantile_summary"].get(q_groups, {})
    p_sum = q_sum.get("portfolio_summary", {})
    ln = p_sum.get("long_net", {})
    lsn = p_sum.get("long_short_net", {})
    return {
        "portfolio": label,
        "valid_periods": s.get("valid_periods", 0),
        "mean_rank_ic": s.get("mean_rank_ic"),
        "rank_icir": s.get("rank_icir"),
        "rank_positive_ratio": s.get("rank_positive_ratio"),
        "nw_tstat": s.get("nw_tstat"),
        "nw_pvalue": s.get("nw_pvalue"),
        "long_net_total_return": ln.get("total_return"),
        "long_net_annual_return": ln.get("annual_return"),
        "long_net_sharpe": ln.get("sharpe"),
        "ls_net_total_return": lsn.get("total_return"),
        "portfolio_status": q_sum.get("status", "not_computed"),
    }


def evaluate_frozen_selection(
    frozen_spec: FrozenSelectionSpec,
    factor_df: pd.DataFrame,
    market_df: pd.DataFrame,
    *,
    eval_start: str,
    eval_end: str,
    config: SelectionConfig,
    calendar: Sequence[str] | None = None,
    exposures_df: pd.DataFrame | None = None,
    universes: Mapping[str, Sequence[str] | pd.DataFrame] | None = None,
    benchmark_df: pd.DataFrame | None = None,
    snapshot_meta: SnapshotMeta | None = None,
    authorized_codes: Sequence[str] | None = None,
    all_candidate_directions: Mapping[str, int] | None = None,
    enforce_embargo_days: int | None = None,
) -> OOSEvaluationResult:
    """Verify FrozenSelectionSpec integrity and evaluate strictly out-of-sample on [eval_start, eval_end]."""
    verify_frozen_spec(frozen_spec)
    e_start = iso_date(eval_start)
    e_end = iso_date(eval_end)
    if e_start > e_end:
        raise SelectionContractError("eval_start must be <= eval_end")
    if e_start <= frozen_spec.selection_as_of:
        raise SelectionContractError(
            f"OOS eval_start ({e_start}) must be strictly > frozen_spec.selection_as_of ({frozen_spec.selection_as_of})"
        )

    cal = (
        validate_calendar(calendar)
        if calendar is not None
        else validate_calendar(sorted(market_df["date"].astype(str).unique().tolist()))
    )
    if enforce_embargo_days is not None:
        gap = sum(1 for d in cal if frozen_spec.selection_as_of < d < e_start)
        if gap < enforce_embargo_days:
            raise SelectionContractError(
                f"Trading-day gap ({gap}) between selection_as_of ({frozen_spec.selection_as_of}) "
                f"and eval_start ({e_start}) is < enforce_embargo_days ({enforce_embargo_days})."
            )

    warnings: list[str] = []
    f_val = validate_factor_df(factor_df)
    f_oos = f_val.loc[(f_val["date"] >= e_start) & (f_val["date"] <= e_end)].copy()

    # Build composites strictly on OOS dates (cross-sectional standardization uses only each OOS date)
    comp_frames: list[pd.DataFrame] = []
    cov_logs: list[pd.DataFrame] = []

    if not frozen_spec.is_empty:
        sel_df, sel_log = build_composite_factor_df(
            f_oos,
            frozen_spec.selected_factors,
            frozen_spec.directions,
            frozen_spec.weights,
            composite_name="__selected_weighted__",
            standardize_method=frozen_spec.standardize_method,
            min_factor_availability=frozen_spec.min_factor_availability,
            min_stocks=config.lab_config.min_stocks,
        )
        comp_frames.append(sel_df)
        cov_logs.append(sel_log)

        ew_weights = {f: 1.0 / len(frozen_spec.selected_factors) for f in frozen_spec.selected_factors}
        ew_df, ew_log = build_composite_factor_df(
            f_oos,
            frozen_spec.selected_factors,
            frozen_spec.directions,
            ew_weights,
            composite_name="__selected_equal_weight__",
            standardize_method=frozen_spec.standardize_method,
            min_factor_availability=frozen_spec.min_factor_availability,
            min_stocks=config.lab_config.min_stocks,
        )
        comp_frames.append(ew_df)
        cov_logs.append(ew_log)

    raw_all_factors: list[str] = []
    if all_candidate_directions:
        raw_all_factors = sorted(all_candidate_directions.keys())
        raw_weights = {f: 1.0 / len(raw_all_factors) for f in raw_all_factors}
        raw_df, raw_log = build_composite_factor_df(
            f_oos,
            raw_all_factors,
            all_candidate_directions,
            raw_weights,
            composite_name="__raw_all_candidates__",
            standardize_method=frozen_spec.standardize_method,
            min_factor_availability=frozen_spec.min_factor_availability,
            min_stocks=config.lab_config.min_stocks,
        )
        comp_frames.append(raw_df)
        cov_logs.append(raw_log)

    combined_f = pd.concat([f_oos] + [df for df in comp_frames if not df.empty], ignore_index=True)
    cov_log_df = pd.concat(cov_logs, ignore_index=True) if cov_logs else pd.DataFrame(
        columns=["date", "composite", "n_stocks_any_factor", "n_stocks_valid", "n_dropped_low_availability"]
    )

    if combined_f.empty:
        return OOSEvaluationResult(
            status="empty_selection" if frozen_spec.is_empty else "no_result",
            frozen_spec=frozen_spec,
            eval_range=(e_start, e_end),
            selected_composite=None,
            equal_weight_composite=None,
            raw_all_composite=None,
            per_factor_oos=pd.DataFrame(),
            comparison_table=pd.DataFrame(),
            composite_coverage_log=cov_log_df,
            warnings=["No factor observations available in the requested OOS evaluation range."],
        )

    oos_engine = FactorLabEngine(
        combined_f,
        market_df,
        calendar=cal,
        exposures_df=exposures_df,
        universes=universes,
        benchmark_df=benchmark_df,
        snapshot_meta=snapshot_meta,
        authorized_codes=authorized_codes,
    )

    q_tuple = (config.quantile_groups,) if config.lab_config.quantiles else ()
    eval_lab_cfg = replace(
        config.lab_config,
        start=e_start,
        end=e_end,
        horizons=(frozen_spec.target_horizon,),
        neutralization_modes=(frozen_spec.neutralization_mode,),
        universes=(frozen_spec.universe,),
        quantiles=q_tuple,
        direction=1,
        include_legacy_rankic=False,
    )

    def _eval_one(name: str, direction: int = 1) -> dict[str, Any] | None:
        if name not in oos_engine.available_factors:
            return None
        cfg = replace(eval_lab_cfg, direction=direction)
        res = oos_engine.evaluate_factor(name, cfg)
        return res.to_downstream_payload(
            universe=frozen_spec.universe,
            mode=frozen_spec.neutralization_mode,
            horizon=frozen_spec.target_horizon,
        )

    sel_payload = _eval_one("__selected_weighted__", direction=1) if not frozen_spec.is_empty else None
    ew_payload = _eval_one("__selected_equal_weight__", direction=1) if not frozen_spec.is_empty else None
    raw_payload = _eval_one("__raw_all_candidates__", direction=1) if raw_all_factors else None

    # Per-factor OOS audit (honestly retains poor OOS performers!)
    per_factor_rows: list[dict[str, Any]] = []
    for fname in frozen_spec.selected_factors:
        d = frozen_spec.directions[fname]
        f_payload = _eval_one(fname, direction=d)
        if f_payload is None:
            per_factor_rows.append(
                {
                    "factor_name": fname,
                    "direction": d,
                    "weight": frozen_spec.weights[fname],
                    "valid_periods": 0,
                    "directed_rank_ic": None,
                    "directed_rank_icir": None,
                    "nw_tstat": None,
                }
            )
            continue
        s = f_payload["ic_summary"]
        per_factor_rows.append(
            {
                "factor_name": fname,
                "direction": d,
                "weight": frozen_spec.weights[fname],
                "valid_periods": s["valid_periods"],
                "directed_rank_ic": float(s["mean_rank_ic"]) * d if s["mean_rank_ic"] is not None else None,
                "directed_rank_icir": float(s["rank_icir"]) * d if s["rank_icir"] is not None else None,
                "nw_tstat": float(s["nw_tstat"]) * d if s["nw_tstat"] is not None else None,
            }
        )
    per_factor_df = pd.DataFrame(per_factor_rows)

    comp_rows = [
        _extract_comparison_row("selected_weighted", sel_payload, config.quantile_groups),
        _extract_comparison_row("selected_equal_weight", ew_payload, config.quantile_groups),
        _extract_comparison_row("raw_all_candidates", raw_payload, config.quantile_groups),
    ]
    comp_table = pd.DataFrame(comp_rows)

    if frozen_spec.is_empty:
        status = "empty_selection"
        warnings.append("Frozen selection spec is empty (0 factors passed criteria); evaluated raw_all baseline only.")
    elif sel_payload is None or sel_payload["ic_summary"]["valid_periods"] == 0:
        status = "no_result"
        warnings.append("Selected composite produced 0 valid OOS periods.")
    else:
        status = "evaluated"

    return OOSEvaluationResult(
        status=status,
        frozen_spec=frozen_spec,
        eval_range=(e_start, e_end),
        selected_composite=sel_payload,
        equal_weight_composite=ew_payload,
        raw_all_composite=raw_payload,
        per_factor_oos=per_factor_df,
        comparison_table=comp_table,
        composite_coverage_log=cov_log_df,
        warnings=warnings,
    )
