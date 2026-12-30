"""Datewise, equal-weight single-feature comparisons inside A."""

import numpy as np
import pandas as pd

from .grouping import assign_groups
from .shape import summarize_shape


KEYS = ["date", "stock_code"]
RETURN_COLUMNS = ["entry_date", "exit_date", "forward_return", "return_status"]
GROUP_COUNTS = ("group_member_count", "count")
BASE_COUNTS = ("original_pool_count", "original_return_count")
FEATURE_COUNTS = ("feature_pool_count", "matched_return_count", "feature_distinct_count", "rank_ic_count")
WINDOW_COLUMNS = ["entry_date", "exit_date", "return_window_overlaps"]
MEMBERSHIP_COLUMNS = [
    "date", "stock_code", "feature", "group", "value", "feature_percentile", "return_valid",
]


def _return_panel(state, dates):
    returns = state["forward_returns"].loc[:, KEYS + RETURN_COLUMNS]
    panel = state["base_members"].loc[:, KEYS].merge(
        returns, on=KEYS, how="left", validate="one_to_one"
    )
    raw_return = panel["forward_return"].to_numpy(dtype=float, na_value=np.nan)
    valid = panel["return_status"].eq("ok").fillna(False) & np.isfinite(raw_return)
    panel["forward_return"] = np.where(valid, raw_return, np.nan)
    base = panel.groupby("date", sort=False).agg(
        original_pool_count=("stock_code", "size"),
        original_return_count=("forward_return", "count"),
        original_base_return=("forward_return", "mean"),
        entry_date=("entry_date", "first"),
        exit_date=("exit_date", "first"),
    )
    windows = panel.groupby("date", sort=False)[["entry_date", "exit_date"]].nunique()
    if windows.gt(1).any().any():
        raise ValueError("forward_returns must share an entry and exit date within each signal date")
    if not panel["date"].isin(dates).all():
        raise ValueError("base_members dates must belong to signal_dates")
    base = base.reindex(dates)
    base[list(BASE_COUNTS)] = base[list(BASE_COUNTS)].fillna(0).astype("int64")
    base.index.name = "date"
    base["return_window_overlaps"] = _overlapping_windows(base)
    return panel.loc[:, KEYS + ["forward_return"]], base


def _overlapping_windows(base):
    """Mark both sides of any observed close-to-close window intersection."""
    overlap = pd.Series(pd.NA, index=base.index, dtype="boolean")
    observed = base.loc[
        base["original_return_count"].gt(0) & base["entry_date"].lt(base["exit_date"])
    ].sort_values(["entry_date", "exit_date"], kind="stable")
    entry = observed["entry_date"]
    exit_ = observed["exit_date"]
    intersects_previous = entry.lt(exit_.cummax().shift())
    intersects_later = exit_.gt(entry.shift(-1))
    overlap.loc[observed.index] = intersects_previous | intersects_later
    return overlap


def _rank_ic(pool):
    """Spearman correlation using average ties over finite feature/return pairs."""
    paired = pool.loc[pool["forward_return"].notna(), ["date", "value", "forward_return"]]
    grouped = paired.groupby("date", sort=False)
    ranks = grouped[["value", "forward_return"]].rank(method="average")
    centered = ranks - ranks.groupby(paired["date"], sort=False).transform("mean")
    value = centered["value"]
    label = centered["forward_return"]
    products = pd.DataFrame({
        "cov": value * label,
        "value_square": value ** 2,
        "label_square": label ** 2,
    }).groupby(paired["date"], sort=False).sum()
    denominator = np.sqrt(products["value_square"] * products["label_square"])
    count = grouped.size()
    return products["cov"].div(denominator.where(denominator.gt(0) & count.ge(3)))


def _feature_daily(panel, date_base, group_grid, group_count, feature, values, membership_dtype):
    frame = panel.join(assign_groups(values, panel["date"], group_count))
    pool = frame.loc[frame["value"].notna()].copy()
    feature_dates = pool.groupby("date", sort=False).agg(
        feature_pool_count=("value", "size"),
        feature_distinct_count=("value", "nunique"),
        matched_return_count=("forward_return", "count"),
        matched_base_return=("forward_return", "mean"),
    )
    feature_dates["rank_ic_count"] = feature_dates["matched_return_count"]
    feature_dates["rank_ic"] = _rank_ic(pool)
    groups = pool.loc[pool["group"].notna()].groupby(["date", "group"], sort=False).agg(
        group_member_count=("value", "size"),
        count=("forward_return", "count"),
        mean_return=("forward_return", "mean"),
        median_stock_return=("forward_return", "median"),
        min_value=("value", "min"),
        max_value=("value", "max"),
        min_percentile=("feature_percentile", "min"),
        max_percentile=("feature_percentile", "max"),
    ).reindex(group_grid)
    daily = groups.reset_index().join(date_base, on="date").join(feature_dates, on="date")
    count_cols = list(GROUP_COUNTS + FEATURE_COUNTS)
    daily[count_cols] = daily[count_cols].fillna(0).astype("int64")
    daily.insert(1, "feature", feature)
    daily["group_percentile_lower"] = (daily["group"] - 1) / group_count
    daily["group_percentile_upper"] = daily["group"] / group_count
    daily["group_percentile_closed"] = "right"
    daily["excess_return"] = daily["mean_return"] - daily["matched_base_return"]
    daily["excess_vs_original"] = daily["mean_return"] - daily["original_base_return"]
    daily["feature_coverage"] = _ratio(daily, "feature_pool_count", "original_pool_count")
    daily["matched_return_coverage"] = _ratio(daily, "matched_return_count", "original_return_count")
    daily["group_return_coverage"] = _ratio(daily, "count", "group_member_count")
    daily["feature_sample_reduction"] = daily["original_pool_count"] - daily["feature_pool_count"]
    daily["matched_return_sample_reduction"] = daily["original_return_count"] - daily["matched_return_count"]
    daily["group_sample_reduction"] = daily["original_pool_count"] - daily["group_member_count"]
    daily["group_return_sample_reduction"] = daily["matched_return_count"] - daily["count"]
    daily["status"] = np.select(
        [
            daily["original_pool_count"].eq(0),
            daily["feature_pool_count"].eq(0),
            daily["group_member_count"].eq(0),
            daily["count"].eq(0),
        ],
        ["no_base_members", "no_feature_values", "empty_group", "no_group_returns"],
        default="ok",
    )
    membership = None
    if membership_dtype is not None:
        pool["return_valid"] = pool["forward_return"].notna()
        pool["feature"] = pd.Series(feature, index=pool.index, dtype=membership_dtype)
        membership = pool.loc[:, MEMBERSHIP_COLUMNS]
    return daily, membership


def _ratio(frame, numerator, denominator):
    return frame[numerator].div(frame[denominator].where(frame[denominator].gt(0)))


def _positive_rate(data):
    observed = data.dropna()
    return observed.gt(0).mean()


def _lower_tail(data):
    return data.quantile(0.05)


def _stack(frames):
    populated = [frame for frame in frames if not frame.empty]
    return pd.concat(populated, ignore_index=True) if populated else frames[0]


def _summarize_groups(daily):
    paired = daily["mean_return"].notna()
    summary = daily.assign(
        paired_matched_base=daily["matched_base_return"].where(paired),
        paired_original_base=daily["original_base_return"].where(paired),
        overlapping=daily["return_window_overlaps"].where(paired),
    ).groupby(["feature", "group"], sort=False).agg(
        date_count=("date", "size"),
        valid_date_count=("mean_return", "count"),
        stock_observation_count=("count", "sum"),
        group_membership_count=("group_member_count", "sum"),
        original_membership_count=("original_pool_count", "sum"),
        feature_membership_count=("feature_pool_count", "sum"),
        feature_coverage=("feature_coverage", "mean"),
        matched_return_coverage=("matched_return_coverage", "mean"),
        mean_return=("mean_return", "mean"),
        median_return=("mean_return", "median"),
        positive_return_rate=("mean_return", _positive_rate),
        return_std=("mean_return", "std"),
        return_p05=("mean_return", _lower_tail),
        worst_return=("mean_return", "min"),
        matched_base_return=("paired_matched_base", "mean"),
        original_base_return=("paired_original_base", "mean"),
        mean_excess_return=("excess_return", "mean"),
        median_excess_return=("excess_return", "median"),
        relative_win_rate=("excess_return", _positive_rate),
        excess_return_std=("excess_return", "std"),
        excess_return_p05=("excess_return", _lower_tail),
        mean_excess_vs_original=("excess_vs_original", "mean"),
        relative_win_rate_vs_original=("excess_vs_original", _positive_rate),
        min_value=("min_value", "min"),
        max_value=("max_value", "max"),
        min_percentile=("min_percentile", "min"),
        max_percentile=("max_percentile", "max"),
        group_percentile_lower=("group_percentile_lower", "first"),
        group_percentile_upper=("group_percentile_upper", "first"),
        group_percentile_closed=("group_percentile_closed", "first"),
        overlap_known_date_count=("overlapping", "count"),
        overlap_date_count=("overlapping", "sum"),
    ).reset_index()
    summary["missing_return_date_count"] = summary["date_count"] - summary["valid_date_count"]
    summary["group_sample_reduction"] = summary["original_membership_count"] - summary["group_membership_count"]
    return summary


def evaluate_single(config, state):
    """Evaluate each unique feature in frozen manifest order over the A pool."""
    group_count = config["group_count"]
    dates = pd.DatetimeIndex(state["signal_dates"])
    features = list(dict.fromkeys(attempt["feature"] for attempt in state["feature_manifest"]))
    if not features:
        raise ValueError("feature_manifest must contain the frozen feature attempts")
    panel, base = _return_panel(state, dates)
    values = panel.loc[:, KEYS].merge(
        state["feature_values"], on=KEYS, how="left", validate="one_to_one",
    )
    base_returns = base.drop(columns=WINDOW_COLUMNS)
    grid = pd.MultiIndex.from_product([dates, range(1, group_count + 1)], names=["date", "group"])
    daily_frames = []
    memberships = []
    shapes = []
    rank_ic_frames = []
    missing = pd.Series(np.nan, index=panel.index)
    # The report-only caller explicitly opts out. Public results and exposure
    # diagnostics may consume membership even for a redacted report.
    omit_membership = (
        state.get("retain_single_membership") is False
        and bool(config.get("output_dir"))
        and config.get("include_securities") is not True
        and "exposures" not in state
        and "exposure_manifest" not in state
    )
    membership_dtype = None if omit_membership else pd.CategoricalDtype(categories=features)
    for feature in features:
        feature_values = missing if feature in KEYS else values.get(feature, missing)
        daily, membership = _feature_daily(
            panel, base_returns, grid, group_count, feature, feature_values, membership_dtype,
        )
        daily_frames.append(daily)
        if membership is not None:
            memberships.append(membership)
        rank_ic = daily.loc[daily["group"].eq(1), [
            "date", "feature", "rank_ic", "rank_ic_count",
        ]]
        rank_ic_frames.append(rank_ic)
        shapes.append({
            "feature": feature,
            **summarize_shape(daily, group_count),
            "rank_ic_mean": rank_ic["rank_ic"].mean(),
            "rank_ic_median": rank_ic["rank_ic"].median() if rank_ic["rank_ic"].notna().any() else np.nan,
            "rank_ic_date_count": rank_ic["rank_ic"].count(),
        })

    daily = _stack(daily_frames).join(base[WINDOW_COLUMNS], on="date")
    rank_ic_daily = _stack(rank_ic_frames).join(base[WINDOW_COLUMNS], on="date")
    result = {
        "single_daily": daily,
        "single_summary": _summarize_groups(daily),
        "single_shapes": pd.DataFrame(shapes),
    }
    if not omit_membership:
        result["single_membership"] = _stack(memberships)
    result["single_rankic"] = rank_ic_daily
    return result
