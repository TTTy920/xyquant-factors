"""Date-level inference for the complete, predeclared explore test family."""

import math
from statistics import NormalDist

import numpy as np
import pandas as pd

from ..statistics import _hac_se, _holm
from .stability import evaluate_stability


PAIR_OPERANDS = {
    "excess_return": ("mean_return", "matched_base_return"),
    "increment_vs_row": ("mean_return", "row_mean_return"),
    "increment_vs_column": ("mean_return", "column_mean_return"),
    "interaction_excess_return": ("mean_return", "row_mean_return", "column_mean_return", "matched_base_return"),
}
ROUNDOFF_MULTIPLIER = 8


def _single_attempts(config, state):
    seen = set()
    for attempt_id, item in enumerate(state["feature_manifest"], start=1):
        feature = item["feature"]
        duplicate = feature in seen or item["status"] == "duplicate"
        for group in range(1, config["group_count"] + 1):
            yield {
                "test_kind": "single", "attempt_id": attempt_id,
                "feature": feature, "feature_b": None,
                "group": group, "group_b": None, "metric": "excess_return",
                "attempt_status": "duplicate" if duplicate else "primary",
                "source_status": item["status"],
            }
        seen.add(feature)


def _pair_attempts(config, state):
    seen = set()
    settings = config["interaction"]
    ledger = state.get("pair_attempts")
    reasons = ledger.set_index("attempt")["reason"].to_dict() if ledger is not None else {}
    for attempt_id, (first, second) in enumerate(state["pair_plan"], start=1):
        pair = frozenset((first, second))
        duplicate = pair in seen
        self_pair = first == second
        for group_a in range(1, settings["group_count"] + 1):
            for group_b in range(1, settings["group_count"] + 1):
                for metric in PAIR_OPERANDS:
                    yield {
                        "test_kind": "pair", "attempt_id": attempt_id,
                        "feature": first, "feature_b": second,
                        "group": group_a, "group_b": group_b, "metric": metric,
                        "attempt_status": "duplicate" if duplicate else "primary",
                        "source_status": reasons.get(attempt_id) or (
                            "self_pair" if self_pair else "requested"
                        ),
                    }
        seen.add(pair)


def _actual_windows(forward, sessions, as_of):
    """Recover one authoritative holding interval per signal date."""
    windows = forward[["date", "entry_date", "exit_date"]].drop_duplicates()
    windows = windows.loc[~windows["date"].duplicated(keep=False)]
    known = (
        windows["entry_date"].ge(windows["date"])
        & windows["exit_date"].gt(windows["entry_date"])
        & windows["exit_date"].le(as_of)
        & windows["entry_date"].isin(sessions)
        & windows["exit_date"].isin(sessions)
    )
    return windows.loc[known].set_index("date")


def _date_groups(table, keys, values, operands):
    scale = table.reindex(columns=operands).abs().max(axis=1)
    daily = table[keys + ["date"]].assign(value=values, roundoff_scale=scale)
    return {
        key: cohort[["date", "value", "roundoff_scale"]]
        for key, cohort in daily.groupby(keys, sort=False, observed=True)
    }


def _cohort(attempt, single, pair, windows, schedule):
    kind, first, second, group_a, group_b, metric = (
        attempt[key] for key in ("test_kind", "feature", "feature_b", "group", "group_b", "metric")
    )
    empty = pd.DataFrame({"date": pd.Series(dtype="datetime64[ns]"),
                          "value": pd.Series(dtype=float)})
    if attempt["attempt_status"] == "duplicate":
        return empty, "duplicate", 0, 0
    if attempt["source_status"] == "self_pair":
        return empty, "self_pair", 0, 0
    if kind == "single":
        daily = single.get((first, group_a), empty)
    else:
        daily = pair.get(metric, {}).get((first, second, group_a, group_b), empty)
        if daily.empty:
            transposed = {"increment_vs_row": "increment_vs_column",
                          "increment_vs_column": "increment_vs_row"}.get(metric, metric)
            daily = pair.get(transposed, {}).get((second, first, group_b, group_a), empty)
    duplicate = daily["date"].duplicated(keep=False)
    ambiguous_dates = daily.loc[duplicate, "date"].nunique()
    finite = np.isfinite(daily["value"].to_numpy(dtype=float, na_value=np.nan))
    observed = daily.loc[~duplicate & finite].join(windows, on="date")
    known = observed["entry_date"].notna() & observed["date"].isin(schedule)
    unknown_dates = int((~known).sum())
    status = "unknown_overlap" if unknown_dates else "no_observations"
    return observed.loc[known], status, ambiguous_dates, unknown_dates


def _overlap_lags(positions, entries, exits):
    """Largest observation-grid lag sharing close-to-close return increments."""
    order = np.argsort(entries, kind="stable")
    sorted_entries = entries[order]
    overlap = 0
    stops = np.searchsorted(sorted_entries, exits[order], side="left")
    for offset, (observed, stop) in enumerate(zip(order, stops)):
        # Touching closes share no close-to-close increments.
        candidates = order[offset + 1:stop]
        if len(candidates):
            overlap = max(overlap, int(np.abs(positions[candidates] - positions[observed]).max()))
    return overlap


def _estimate(cohort, schedule, sessions, alpha, min_dates):
    cohort = cohort.sort_values("date")
    values = cohort["value"].to_numpy(dtype=float)
    n = len(values)
    mean = float(values.mean()) if n else None
    row = {
        "n_dates": n,
        "mean": mean,
        "date_sd": float(values.std(ddof=1)) if n >= 2 else None,
        "date_sd_roundoff_floor": None,
        "overlap_lags": None,
        "hac_lags": None,
        "hac_se": None,
        "ci_low": None,
        "ci_high": None,
        "p_value": None,
        "holm_p_value": None,
        "fdr_p_value": None,
        "significant": None,
        "status": "insufficient_dates",
    }
    if not n:
        return row
    positions = schedule.get_indexer(cohort["date"])
    entries = sessions.get_indexer(cohort["entry_date"])
    exits = sessions.get_indexer(cohort["exit_date"])
    if (positions < 0).any() or (entries < 0).any() or (exits <= entries).any():
        row["status"] = "unknown_overlap"
        return row
    overlap = _overlap_lags(positions, entries, exits)
    auto_lags = int(4 * (n / 100) ** (2 / 9))
    lags = max(auto_lags, overlap)
    row.update(overlap_lags=overlap, hac_lags=lags)
    if n < max(min_dates, 2 * (lags + 1)):
        return row
    # The endpoint return is a close ratio minus one. A contrast of two small
    # returns still inherits roundoff at unit scale, or at the larger scale of
    # the return operands if their subtraction cancels.
    scale = max(1.0, float(np.abs(values).max()), float(cohort["roundoff_scale"].max()))
    floor = ROUNDOFF_MULTIPLIER * np.finfo(values.dtype).eps * scale
    row["date_sd_roundoff_floor"] = floor
    if not math.isfinite(row["date_sd"]) or row["date_sd"] <= floor:
        row["status"] = "degenerate_variance"
        return row
    se = _hac_se(values, positions, lags)
    if se <= 0 or not math.isfinite(se):
        row["status"] = "degenerate_variance"
        return row
    critical = -NormalDist().inv_cdf(alpha / 2)
    row.update(
        status="ok",
        hac_se=se,
        ci_low=mean - critical * se,
        ci_high=mean + critical * se,
        p_value=math.erfc(abs(mean / se) / math.sqrt(2)),
    )
    return row


def _adjust_family(rows, alpha):
    """Retain every planned candidate in the Holm and BH denominators."""
    _holm(rows)
    ordered = sorted(
        (row for row in rows if row["p_value"] is not None),
        key=lambda row: row["p_value"],
    )
    adjusted = 1.0
    for rank, row in reversed(list(enumerate(ordered, start=1))):
        adjusted = min(adjusted, len(rows) * row["p_value"] / rank)
        row["fdr_p_value"] = adjusted
        row["significant"] = row["holm_p_value"] <= alpha


def evaluate_statistics(config, state):
    """Evaluate all frozen single-group and pair-cell excess-return attempts.

    Every non-testable or repeated attempt retains a slot in the multiplicity
    family. Research dates are in-sample under the explore v1 contract.
    """
    alpha = 0.05
    min_dates = 20
    sessions = pd.DatetimeIndex(state["calendar"]["date"])
    schedule = pd.DatetimeIndex(state["signal_dates"])
    windows = _actual_windows(state["forward_returns"], sessions, pd.Timestamp(config["as_of"]))
    singles = state["single_daily"]
    valid_single = singles["count"].gt(0) & np.isfinite(
        pd.to_numeric(singles["mean_return"], errors="coerce"),
    ) & np.isfinite(pd.to_numeric(singles["matched_base_return"], errors="coerce"))
    single = _date_groups(
        singles, ["feature", "group"], singles["excess_return"].where(valid_single),
        ["mean_return", "matched_base_return"],
    )
    attempts = list(_single_attempts(config, state))
    pair = {}
    if config["interaction"]["enabled"]:
        pairs = state["pair_daily"]
        attempts.extend(_pair_attempts(config, state))
        pair_keys = ["feature_a", "feature_b", "group_a", "group_b"]
        present = pairs["count"].gt(0)
        contrasts = {metric: pairs[metric] for metric in PAIR_OPERANDS if metric in pairs}
        contrasts["excess_return"] = pairs["mean_return"] - pairs["matched_base_return"]
        pair = {
            metric: _date_groups(pairs, pair_keys, values.where(present), PAIR_OPERANDS[metric])
            for metric, values in contrasts.items()
        }

    rows = []
    daily_tables = []
    for test_id, attempt in enumerate(attempts, start=1):
        cohort, status, duplicate_dates, unknown_dates = _cohort(
            attempt, single, pair, windows, schedule,
        )
        estimate = _estimate(cohort, schedule, sessions, alpha, min_dates)
        if duplicate_dates or unknown_dates or cohort.empty:
            estimate.update(
                status="ambiguous_daily_rows" if duplicate_dates else status,
                hac_se=None, ci_low=None, ci_high=None, p_value=None,
            )
        rows.append({
            **attempt, **estimate, "test_id": test_id, "duplicate_dates": duplicate_dates,
            "unknown_interval_dates": unknown_dates, "sample_scope": "in_sample",
            "independent_validation": "unavailable",
        })
        if not cohort.empty:
            daily_tables.append(cohort[["date", "value"]].assign(
                test_id=test_id, test_kind=attempt["test_kind"],
                feature=attempt["feature"], group=attempt["group"],
            ))

    _adjust_family(rows, alpha)
    statistics = pd.DataFrame(rows).rename(columns={
        "mean": "estimate", "n_dates": "n_obs",
        "holm_p_value": "p_adjusted", "fdr_p_value": "p_fdr",
    })
    statistics["family_size"] = len(attempts)
    daily = pd.concat(daily_tables, ignore_index=True) if daily_tables else pd.DataFrame({
        **dict.fromkeys(["test_id", "test_kind", "feature", "group"], pd.Series(dtype=object)),
        "date": pd.Series(dtype="datetime64[ns]"),
        "value": pd.Series(dtype=float),
    })
    diagnostics = evaluate_stability(config, {
        **state, "statistics": statistics, "statistics_daily": daily,
    })
    design = pd.DataFrame([{
        "sample_scope": "in_sample",
        "independent_validation": "unavailable",
        "estimate": "equal_weight_signal_dates",
        "single_metrics": "excess_return",
        "pair_metrics": " / ".join(PAIR_OPERANDS),
        "interval": "pointwise_two_sided_bartlett_hac_normal",
        "alpha": alpha,
        "min_dates": min_dates,
        "min_dates_relative_to_bandwidth": "2 * (hac_lags + 1)",
        "date_sd_roundoff_floor": (
            f"{ROUNDOFF_MULTIPLIER} * float64_eps * max(1, abs(contrasts), abs(return_operands))"
        ),
        "primary_adjustment": "Holm",
        "supplemental_adjustment": "Benjamini-Hochberg (exploratory under dependence)",
        "family_size": len(attempts),
        "tested_count": sum(row["p_value"] is not None for row in rows),
        "untestable_count": sum(row["p_value"] is None for row in rows),
    }])
    warnings = []
    if any(row["unknown_interval_dates"] or row["duplicate_dates"] for row in rows):
        warnings.append("部分日度对照重复或持有区间不可核实，对应检验未报告显著性。")
    return {"statistics": statistics, "statistical_design": design, "warnings": warnings, **diagnostics}
