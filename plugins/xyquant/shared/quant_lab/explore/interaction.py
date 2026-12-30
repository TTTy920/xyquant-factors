"""Explicitly requested, in-sample 3×3 interaction diagnostics."""

from itertools import combinations, islice

import numpy as np
import pandas as pd

from .correlation import KEYS, _correlation_table, feature_panel, requested_features
from .grouping import assign_groups


GROUPS = range(1, 4)
PAIR = ["feature_a", "feature_b"]
CELL = [*PAIR, "group_a", "group_b"]
MARGIN = [*PAIR, "axis", "group"]
BASE = [
    "base_count", "base_return_count", "original_base_return",
    "matched_count", "matched_return_count", "matched_base_return",
]
DAILY = [
    "date", *CELL, "eligible_count", "count", "mean_return",
    *BASE, "row_count", "row_mean_return", "column_count", "column_mean_return",
    "excess_return", "row_excess_return", "column_excess_return",
    "increment_vs_row", "increment_vs_column", "interaction_excess_return",
]
MARGINALS = [
    "date", *MARGIN, "eligible_count", "count", "mean_return",
    "matched_count", "matched_return_count", "matched_base_return", "excess_return",
]
SUMMARY = [
    *CELL, "signal_dates", "eligible_dates", "n_obs",
    "eligible_count", "count", "min_daily_count", "max_daily_count",
    "mean_return", "mean_excess_return", "positive_excess_rate",
    "mean_increment_vs_row", "mean_increment_vs_column", "mean_interaction_excess_return",
]
ATTEMPTS = ["attempt", *PAIR, "status", "reason", "redundancy"]


def _plan(options, state, names):
    """Use the engine's frozen plan or derive the same bounded plan standalone."""
    limit = options.get("max_pairs", 10)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("interaction.max_pairs must be a positive integer")
    if options.get("group_count", 3) != 3:
        raise ValueError("interaction requires a 3×3 grid")
    automatic = options.get("auto", False)
    explicit = options.get("pairs", [])
    if automatic and explicit:
        raise ValueError("interaction.auto and interaction.pairs are mutually exclusive")
    if "pair_plan" in state:
        plan = state["pair_plan"]
    elif automatic:
        plan = list(islice(combinations(names, 2), limit))
    else:
        plan = explicit
    if len(plan) > limit:
        raise ValueError("interaction pair plan exceeds interaction.max_pairs")
    if not plan and not automatic:
        raise ValueError("enabled interaction requires explicit pairs or auto=true")
    for pair in plan:
        if (
            not isinstance(pair, (list, tuple)) or len(pair) != 2
            or not all(isinstance(name, str) and name for name in pair)
        ):
            raise ValueError("each interaction pair must contain two feature names")
    return plan


def _aggregate(frame, keys, grid):
    grouped = frame.groupby(keys, sort=False)["forward_return"]
    result = grouped.agg(eligible_count="size", count="count", mean_return="mean")
    result = result.reindex(grid)
    for name in ["eligible_count", "count"]:
        result[name] = result[name].fillna(0).astype("int64")
    return result.reset_index()


def _groups_grid(dates, keys):
    return pd.MultiIndex.from_product([dates, *[GROUPS for _ in keys]], names=["date", *keys])


def _date_baseline(frame, dates, names):
    counts = frame.groupby("date", sort=False)["forward_return"].agg(["size", "count", "mean"])
    counts = counts.reindex(dates).set_axis(names, axis="columns")
    counts[names[:2]] = counts[names[:2]].fillna(0).astype("int64")
    return counts.reset_index()


def _pair_daily(panel, returns, dates, feature_a, feature_b, original):
    a, b = panel[feature_a], panel[feature_b]
    matched_features = a.notna() & b.notna()
    qualified = panel.loc[matched_features, ["date"]].assign(
        forward_return=returns.loc[matched_features],
    )
    # Both axes use the same feature-valid intersection, before outcomes are filtered.
    qualified["group_a"] = assign_groups(a.loc[matched_features], qualified["date"], len(GROUPS))["group"]
    qualified["group_b"] = assign_groups(b.loc[matched_features], qualified["date"], len(GROUPS))["group"]
    matched = _date_baseline(qualified, dates, BASE[3:])
    daily = _aggregate(
        qualified, ["date", "group_a", "group_b"], _groups_grid(dates, ["group_a", "group_b"]),
    )
    daily = daily.merge(original, on="date").merge(matched, on="date")
    margins = []
    for group, axis, prefix in [("group_a", "a", "row"), ("group_b", "b", "column")]:
        marginal = _aggregate(qualified, ["date", group], _groups_grid(dates, [group]))
        daily = daily.merge(
            marginal[["date", group, "count", "mean_return"]].rename(
                columns={"count": f"{prefix}_count", "mean_return": f"{prefix}_mean_return"},
            ),
            on=["date", group], validate="many_to_one",
        )
        marginal = marginal.merge(matched, on="date")
        marginal["excess_return"] = marginal["mean_return"] - marginal["matched_base_return"]
        marginal["axis"] = axis
        margins.append(marginal.rename(columns={group: "group"}))
        daily[f"{prefix}_excess_return"] = (
            daily[f"{prefix}_mean_return"] - daily["matched_base_return"]
        )
        daily[f"increment_vs_{prefix}"] = daily["mean_return"] - daily[f"{prefix}_mean_return"]
    daily["excess_return"] = daily["mean_return"] - daily["matched_base_return"]
    daily["interaction_excess_return"] = (
        daily["excess_return"] - daily["row_excess_return"] - daily["column_excess_return"]
    )
    marginal = pd.concat(margins, ignore_index=True)
    daily[PAIR] = feature_a, feature_b
    marginal[PAIR] = feature_a, feature_b
    return daily[DAILY], marginal[MARGINALS]


def _summarize(daily, keys):
    working = daily.assign(
        eligible_date=daily["eligible_count"].gt(0),
        realized_count=daily["count"].where(daily["count"].gt(0)),
        positive_excess=daily["excess_return"].gt(0).where(daily["excess_return"].notna()),
    )
    return working.groupby(keys, sort=False).agg(
        signal_dates=("date", "size"),
        eligible_dates=("eligible_date", "sum"),
        n_obs=("excess_return", "count"),
        eligible_count=("eligible_count", "sum"),
        count=("count", "sum"),
        min_daily_count=("realized_count", "min"),
        max_daily_count=("realized_count", "max"),
        mean_return=("mean_return", "mean"),
        mean_excess_return=("excess_return", "mean"),
        positive_excess_rate=("positive_excess", "mean"),
        mean_increment_vs_row=("increment_vs_row", "mean"),
        mean_increment_vs_column=("increment_vs_column", "mean"),
        mean_interaction_excess_return=("interaction_excess_return", "mean"),
    ).reset_index()


def _skip_reason(feature_a, feature_b, available, seen, redundancy, automatic):
    if feature_a == feature_b:
        return "self_pair"
    if frozenset((feature_a, feature_b)) in seen:
        return "duplicate_pair"
    if feature_a not in available or feature_b not in available:
        return "unavailable_feature"
    if automatic and redundancy in {"duplicate", "positive", "negative"}:
        return "redundant_features"
    return ""


def evaluate_pairs(config, state):
    """Evaluate the frozen pair plan and retain all attempts, including skips."""
    options = config.get("interaction", {})
    enabled = options.get("enabled") is True
    daily_tables, marginal_tables, attempts = [], [], []
    output = {}
    if enabled:
        panel = feature_panel(state)
        names = requested_features(state, panel)
        plan = _plan(options, state, names)
        unavailable = {
            item["feature"] for item in state.get("feature_manifest", [])
            if item.get("status") == "unavailable"
        }
        available = [name for name in names if name in panel and name not in unavailable]
        correlations = state.get("correlations")
        if correlations is None:
            correlations = _correlation_table(panel, available)
            output["correlations"] = correlations
        redundancy_by_pair = {
            frozenset((a, b)): redundancy
            for a, b, redundancy in correlations[[*PAIR, "redundancy"]].itertuples(index=False, name=None)
        }
        dates = pd.DatetimeIndex(
            state.get("signal_dates", panel["date"].unique()), name="date",
        ).unique().sort_values()
        returns = state["forward_returns"]
        returns = returns[KEYS].assign(forward_return=pd.to_numeric(
            returns["forward_return"], errors="coerce",
        ).astype(float).replace([np.inf, -np.inf], np.nan).where(returns["return_status"].eq("ok")))
        outcomes = panel[KEYS].merge(returns, on=KEYS, how="left", validate="one_to_one")
        original = _date_baseline(outcomes, dates, BASE[:3])
        seen = set()
        for number, (a, b) in enumerate(plan, 1):
            key = frozenset((a, b))
            redundancy = redundancy_by_pair.get(key, "unavailable")
            reason = _skip_reason(a, b, available, seen, redundancy, options.get("auto", False))
            seen.add(key)
            if not reason:
                daily, marginal = _pair_daily(panel, outcomes["forward_return"], dates, a, b, original)
                daily_tables.append(daily)
                marginal_tables.append(marginal)
                if not daily["count"].any():
                    reason = "no_evaluable_cells"
            attempts.append({
                "attempt": number, "feature_a": a, "feature_b": b,
                "status": "skipped" if reason else "evaluated",
                "reason": reason, "redundancy": redundancy,
            })
    daily = pd.concat(daily_tables, ignore_index=True) if daily_tables else pd.DataFrame(columns=DAILY)
    marginals = (
        pd.concat(marginal_tables, ignore_index=True)
        if marginal_tables else pd.DataFrame(columns=MARGINALS)
    )
    evaluated = sum(attempt["status"] == "evaluated" for attempt in attempts)
    summary = pd.DataFrame(columns=SUMMARY)
    stability = pd.DataFrame(columns=[*CELL, "period", *SUMMARY[len(CELL):]])
    if not daily.empty:
        summary = _summarize(daily, CELL)
        monthly = daily.assign(period=daily["date"].dt.to_period("M").astype(str))
        stability = _summarize(monthly, [*CELL, "period"])
    output.update({
        "pair_daily": daily,
        "pair_marginals": marginals,
        "pair_summary": summary,
        "pair_stability": stability,
        "pair_attempts": pd.DataFrame.from_records(attempts, columns=ATTEMPTS),
        "pair_attempt_summary": {
            "enabled": enabled, "attempted": len(attempts), "evaluated": evaluated,
            "skipped": len(attempts) - evaluated, "validation": "in_sample_exploratory",
        },
    })
    return output
