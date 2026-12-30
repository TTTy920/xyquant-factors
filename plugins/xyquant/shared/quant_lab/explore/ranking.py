"""Descriptive feature leaderboards on date-equal, matched-pool excess returns."""

from math import isclose, isfinite

import numpy as np
import pandas as pd

from .explanation import explain_rankings


def _number(value):
    if pd.isna(value) or not isfinite(value):
        return None
    return float(value)


def _statistics_index(table):
    identity = {"feature", "group", "metric", "test_kind", "attempt_status"}
    if table is None or table.empty or not identity.issubset(table):
        return {}
    single = table.loc[
        table["metric"].eq("excess_return") & table["test_kind"].eq("single")
        & table["attempt_status"].eq("primary")
    ]
    if single.duplicated(["feature", "group"]).any():
        raise ValueError("duplicate primary single-feature statistics")
    return single.set_index(["feature", "group"]).to_dict("index")


def _confidence(stats, mean, n_dates):
    observed = _number(stats.get("n_obs"))
    same_sample = (mean is not None and observed == n_dates
                   and _number(stats.get("estimate")) is not None
                   and isclose(mean, stats["estimate"], rel_tol=1e-9, abs_tol=1e-12))
    if not same_sample:
        return {
            "statistics_status": "sample_mismatch" if stats and mean is not None else (
                stats.get("status") or "unavailable"
            ),
            "ci_low": None, "ci_high": None, "p_value": None,
            "p_adjusted": None, "p_fdr": None, "credible_positive": False,
        }
    fields = {key: _number(stats.get(key)) for key in (
        "ci_low", "ci_high", "p_value", "p_adjusted", "p_fdr",
    )}
    significance = stats.get("significant")
    credible = (
        stats.get("status") == "ok" and isinstance(significance, (bool, np.bool_))
        and bool(significance) and fields["p_adjusted"] is not None
        and mean > 0 and fields["ci_low"] is not None and fields["ci_low"] > 0
    )
    return {**fields, "statistics_status": stats.get("status"), "credible_positive": credible}


def _group_result(feature, group, cohort, count, schedule, stats):
    eligible = cohort.loc[
        cohort["count"].gt(0) & np.isfinite(cohort["excess_return"])
        & np.isfinite(cohort["mean_return"]) & np.isfinite(cohort["matched_base_return"])
    ]
    excess = eligible["excess_return"]
    mean = _number(excess.mean())
    n_dates = len(eligible)
    months = excess.groupby(eligible["date"].dt.to_period("M"), sort=True).mean()
    scheduled_months = schedule.to_period("M").nunique()
    direction = "low" if group == 1 else "high" if group == count else "middle"
    original = eligible.loc[np.isfinite(eligible["original_base_return"])]
    coverage = {name: _number(cohort[name].mean()) if name in cohort else None for name in (
        "feature_coverage", "matched_return_coverage", "group_return_coverage",
    )}
    bounds = {}
    for field, bound in (("value", "min"), ("value", "max"),
                         ("percentile", "min"), ("percentile", "max")):
        name = f"{bound}_{field}"
        bounds[f"observed_{name}"] = _number(cohort[name].agg(bound)) if name in cohort else None
    return {
        "feature": feature,
        "group": group,
        "direction": direction,
        "percentile_interval": ((group - 1) / count, group / count),
        "percentile_closed": "right",
        "status": "ok" if mean is not None else "no_comparable_returns",
        "coverage_statuses": tuple(sorted(cohort["status"].dropna().unique()))
        if "status" in cohort else (),
        "mean_excess_return": mean,
        "mean_group_return": _number(eligible["mean_return"].mean()),
        "mean_matched_base_return": _number(eligible["matched_base_return"].mean()),
        "mean_original_base_return": _number(original["original_base_return"].mean()),
        "mean_increment_vs_original_a": _number(
            (original["mean_return"] - original["original_base_return"]).mean()
        ),
        "original_base_dates": len(original),
        "relative_win_rate": _number(excess.gt(0).mean()),
        "observed_dates": n_dates,
        "scheduled_dates": len(schedule),
        "missing_dates": len(schedule) - n_dates,
        "date_coverage": n_dates / len(schedule) if len(schedule) else None,
        **coverage,
        **bounds,
        "stock_dates": int(eligible["count"].sum()),
        "first_observed_date": eligible["date"].min() if n_dates else None,
        "last_observed_date": eligible["date"].max() if n_dates else None,
        "observed_months": len(months),
        "scheduled_months": scheduled_months,
        "positive_month_share": _number(months.gt(0).mean()),
        "worst_month_excess": _number(months.min()),
        "stability_status": (
            "insufficient_months" if len(months) < 2 else
            "incomplete_month_coverage" if len(months) != scheduled_months else "ok"
        ),
        **_confidence(stats, mean, n_dates),
    }


def _ordered(rows, rank_key, is_rankable, score):
    ranked = sorted((row for row in rows if is_rankable(row)), key=score)
    unranked = [row for row in rows if not is_rankable(row)]
    return ([dict(row, **{rank_key: pos}) for pos, row in enumerate(ranked, start=1)]
            + [dict(row, **{rank_key: None}) for row in unranked])


def rank_features(config, state):
    """Return one row per feature per slate and a separate ledger of all requests."""
    manifest = state["feature_manifest"]
    if not manifest:
        raise ValueError("feature_manifest must contain the frozen feature attempts")
    attempts = pd.DataFrame.from_records(manifest)
    if "attempt" not in attempts:
        attempts.insert(0, "attempt", range(1, len(attempts) + 1))
    by_feature = {}
    for attempt in manifest:
        by_feature.setdefault(attempt["feature"], []).append(attempt)
    daily = state["single_daily"].sort_values("date", kind="stable")
    if daily.duplicated(["date", "feature", "group"]).any():
        raise ValueError("duplicate single-feature group observations")
    schedule = pd.DatetimeIndex(state["signal_dates"])
    if not schedule.is_unique or schedule.hasnans:
        raise ValueError("signal schedule contains duplicate or missing dates")
    if not daily["date"].isin(schedule).all():
        raise ValueError("single-feature group observations outside signal schedule")
    group_count = config["group_count"]
    if not daily["group"].isin(range(1, group_count + 1)).all():
        raise ValueError("single-feature group observations outside configured group count")
    if not daily["feature"].isin(by_feature).all():
        raise ValueError("single-feature group observations outside manifest")
    cohorts = {key: cohort for key, cohort in daily.groupby(["feature", "group"], observed=True, sort=False)}
    empty = daily.iloc[:0]
    stats_index = _statistics_index(state.get("statistics"))
    best = []
    worst = []
    supported_groups = 0
    for feature, feature_attempts in by_feature.items():
        groups = []
        for group in range(1, group_count + 1):
            key = (feature, group)
            groups.append(_group_result(feature, group, cohorts.get(key, empty), group_count,
                                        schedule, stats_index.get(key, {})))
        supported_groups += sum(row["credible_positive"] for row in groups)
        observed = [row for row in groups if row["mean_excess_return"] is not None]
        if observed:
            top = max(observed, key=lambda row: row["mean_excess_return"])
            bottom = min(observed, key=lambda row: row["mean_excess_return"])
        else:
            reasons = {reason for row in groups for reason in row["coverage_statuses"]}
            top = bottom = dict(
                groups[0], group=None, direction=None, percentile_interval=None, percentile_closed=None,
                coverage_statuses=tuple(sorted(reasons)), group_return_coverage=None,
                observed_min_value=None, observed_max_value=None,
                observed_min_percentile=None, observed_max_percentile=None,
            )
        first = feature_attempts[0]
        meta = {
            "feature_status": first["status"], "feature_reason": first.get("reason"),
            "attempt_count": len(feature_attempts), "repeat_attempt_count": len(feature_attempts) - 1,
        }
        best.append({**top, **meta})
        worst.append({**bottom, **meta})

    comparable = lambda row: row["mean_excess_return"] is not None
    improvement = _ordered(best, "rank", comparable, lambda row: -row["mean_excess_return"])
    adverse = _ordered(worst, "rank", comparable, lambda row: row["mean_excess_return"])
    stability = _ordered(
        best, "stability_rank", lambda row: row["stability_status"] == "ok",
        lambda row: (-row["positive_month_share"], -row["worst_month_excess"],
                     -row["mean_excess_return"]),
    )
    diagnostics = explain_rankings(
        config, improvement, stability, adverse, supported_groups,
        {feature: records[0] for feature, records in by_feature.items()},
    )
    diagnostics.update(
        comparison_metric="excess_return",
        date_weighting="equal",
        baseline="same_date_a_with_valid_feature_and_return",
        date_alignment="within_candidate",
        stability_metric="positive_month_share_then_worst_month_excess",
        stability_group="same_group_as_improvement",
        sample_scope="in_sample",
        attempt_count=len(attempts),
        repeat_attempt_count=len(attempts) - len(by_feature),
    )
    return {
        "ranking": pd.DataFrame.from_records(improvement),
        "stability_ranking": pd.DataFrame.from_records(stability),
        "adverse_ranking": pd.DataFrame.from_records(adverse),
        "ranking_attempts": attempts,
        "ranking_diagnostics": diagnostics,
    }
