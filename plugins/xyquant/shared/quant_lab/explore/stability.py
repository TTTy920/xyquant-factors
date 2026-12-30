"""Descriptive stability diagnostics for the explore test family."""

import numpy as np
import pandas as pd


TEST_KEYS = ["test_id", "test_kind", "attempt_id", "feature", "feature_b", "group", "group_b", "metric"]
EXPOSURE_KEYS = ["date", "stock_code"]


def _periods(daily):
    columns = ["test_id", "period_type", "period", "n_obs", "estimate", "positive_date_share"]
    tables = []
    for name, frequency in (("month", "M"), ("year", "Y")):
        grouped = daily.assign(
            period=daily["date"].dt.to_period(frequency).astype(str),
            positive=daily["value"].gt(0),
        ).groupby(["test_id", "period"], sort=False, observed=True)
        table = grouped.agg(
            n_obs=("value", "size"),
            estimate=("value", "mean"),
            positive_date_share=("positive", "mean"),
        ).reset_index()
        tables.append(table.assign(period_type=name)[columns])
    return pd.concat(tables, ignore_index=True)


def _extreme_dates(cohort, count):
    ranked = cohort.sort_values(["value", "date"], kind="stable")
    n = len(ranked)
    k = min(count, n)
    best = ranked.tail(k)
    worst = ranked.head(k)
    remaining = n - k
    return {
        "extreme_n": k,
        "remaining_n": remaining,
        "best_dates": ", ".join(best["date"].dt.strftime("%Y-%m-%d")),
        "worst_dates": ", ".join(worst["date"].dt.strftime("%Y-%m-%d")),
        "mean_without_best": float(ranked.iloc[:remaining]["value"].mean()) if remaining else None,
        "mean_without_worst": float(ranked.iloc[k:]["value"].mean()) if remaining else None,
    }


def _group_sensitivity(statistics, daily):
    # Compare adjacent realized bins on common dates. This keeps A, B, horizon
    # and the requested grouping fixed and is descriptive.
    keys = ["feature", "group"]
    planned = statistics.loc[
        statistics["test_kind"].eq("single") & statistics["attempt_status"].eq("primary"),
        keys,
    ]
    planned = planned.assign(adjacent_group=planned["group"] + 1)
    planned = planned.loc[planned["adjacent_group"].le(planned["group"].max())]
    observed = daily.loc[daily["test_kind"].eq("single"), ["date", *keys, "value"]]
    higher = observed.assign(group=observed["group"] - 1).rename(columns={"value": "higher"})
    common = observed.merge(higher, on=["date", *keys], validate="one_to_one")
    comparisons = common.assign(gap=common["higher"] - common["value"]).groupby(
        keys, sort=False, observed=True,
    ).agg(
        n_obs=("gap", "size"), estimate=("gap", "mean"),
        lower_group_mean=("value", "mean"), higher_group_mean=("higher", "mean"),
    ).reset_index()
    result = planned.merge(comparisons, on=keys, how="left")
    result["n_obs"] = result["n_obs"].fillna(0).astype(int)
    return result.assign(status=np.where(result["n_obs"].gt(0), "ok", "no_common_dates"))


def _dedup_sensitivity(statistics, correlations):
    singles = statistics.loc[
        statistics["test_kind"].eq("single") & statistics["attempt_status"].eq("primary")
    ]
    names = singles["feature"].drop_duplicates().tolist()
    parent = {name: name for name in names}
    priority = {name: i for i, name in enumerate(names)}

    def representative(name):
        while parent[name] != name:
            name = parent[name]
        return name

    pair_keys = ["feature_a", "feature_b"]
    required = {*pair_keys, "exact_duplicate"}
    available = isinstance(correlations, pd.DataFrame) and required.issubset(correlations)
    if available:
        duplicates = correlations.loc[correlations["exact_duplicate"].eq(True)]
        for first, second in duplicates[pair_keys].itertuples(index=False, name=None):
            if first in parent and second in parent:
                earlier, later = sorted((representative(first), representative(second)), key=priority.get)
                parent[later] = earlier
    table = singles[["feature", "group", "metric", "estimate", "n_obs", "p_adjusted"]].copy()
    table["representative"] = table["feature"].map({name: representative(name) for name in names})
    table["included_in_deduplicated_view"] = table["feature"].eq(table["representative"]) if available else None
    table["status"] = "descriptive_only" if available else "correlations_unavailable"
    return table


def _exposure_metric(members, metric):
    keys = ["date", "feature"]
    group_keys = [*keys, "group"]
    assigned = members.loc[members["group"].notna()]
    baseline = members.groupby(keys, sort=False, observed=True)[metric].agg(
        base_total="size", base_valid="count",
    )
    groups = assigned.groupby(group_keys, sort=False, observed=True)[metric].agg(
        group_total="size", group_valid="count",
    )
    coverage = groups.join(baseline).reset_index()
    complete = coverage["base_total"].eq(coverage["base_valid"]) & coverage["group_total"].eq(
        coverage["group_valid"],
    )
    if metric == "log_market_cap":
        means = assigned.groupby(group_keys, sort=False, observed=True)[metric].mean()
        baseline_means = members.groupby(keys, sort=False, observed=True)[metric].mean()
        contrasts = means.sub(baseline_means).rename("estimate").reset_index()
    else:
        # The largest absolute industry share gap can come from an industry
        # present only in the matched pool, so use the full daily support.
        shares = members.groupby([*keys, metric], sort=False, observed=True).size().rename("base")
        shares = shares.reset_index().join(baseline["base_total"], on=keys)
        group_shares = assigned.groupby([*group_keys, metric], sort=False, observed=True).size()
        cells = coverage[group_keys + ["group_total"]].merge(shares, on=keys)
        cells = cells.join(group_shares.rename("group_n"), on=[*group_keys, metric])
        cells["gap"] = (cells["group_n"].fillna(0) / cells["group_total"]
                        - cells["base"] / cells["base_total"]).abs()
        contrasts = cells.groupby(group_keys, sort=False, observed=True)["gap"].max().reset_index(
            name="estimate",
        )
    coverage["status"] = np.where(complete, "ok", "incomplete_exposures")
    result = coverage.merge(contrasts, on=group_keys, how="left", validate="one_to_one")
    result["estimate"] = result["estimate"].where(complete)
    label = "max_abs_industry_share_gap" if metric == "industry" else "mean_log_market_cap_gap"
    return result.assign(metric=label)


def _exposures(state):
    source = state.get("exposures")
    manifest = state.get("exposure_manifest")
    membership = state.get("single_membership")
    available = isinstance(source, pd.DataFrame) and "available_date" in source
    verified = isinstance(manifest, dict) and manifest.get("pit_status") == "verified"
    members_present = isinstance(membership, pd.DataFrame)
    tables = []
    for metric, label in (
        ("industry", "max_abs_industry_share_gap"), ("market_cap", "mean_log_market_cap_gap"),
    ):
        if not available or metric not in source:
            status = "exposures_unavailable"
        elif not verified:
            status = "exposure_timing_unverified"
        elif not members_present:
            status = "membership_unavailable"
        elif not set(EXPOSURE_KEYS).issubset(source) or not set(
            [*EXPOSURE_KEYS, "feature", "group", "return_valid"],
        ).issubset(membership):
            status = "invalid_exposure_contract"
        else:
            frame = source.loc[
                source["available_date"].le(source["date"]), [*EXPOSURE_KEYS, metric],
            ]
            frame = frame.loc[~frame.duplicated(EXPOSURE_KEYS, keep=False)]
            members = membership.loc[
                membership["return_valid"].eq(True), [*EXPOSURE_KEYS, "feature", "group"],
            ].merge(frame, on=EXPOSURE_KEYS, how="left", validate="many_to_one")
            if metric == "market_cap":
                cap = pd.to_numeric(members[metric], errors="coerce").astype(float)
                members["log_market_cap"] = np.log(cap.where(np.isfinite(cap) & cap.gt(0)))
            else:
                valid = members[metric].map(lambda value: isinstance(value, str) and bool(value.strip()))
                members[metric] = members[metric].where(valid)
            result = _exposure_metric(members, "log_market_cap" if metric == "market_cap" else metric)
            if not result.empty:
                tables.append(result)
                continue
            status = "no_matched_members"
        tables.append(pd.DataFrame([{"metric": label, "status": status}]))
    return pd.concat(tables, ignore_index=True)


def evaluate_stability(config, state):
    """Return descriptive, in-sample sensitivities on the frozen test grid."""
    statistics = state["statistics"]
    daily = state["statistics_daily"]
    schedule = pd.DatetimeIndex(state["signal_dates"])
    keys = statistics[TEST_KEYS + ["attempt_status", "sample_scope"]]
    periods = pd.DataFrame([
        {"period_type": name, "period": period}
        for name, code in (("month", "M"), ("year", "Y"))
        for period in schedule.to_period(code).astype(str).unique()
    ], columns=["period_type", "period"])
    table = keys.merge(periods, how="cross").merge(
        _periods(daily), on=["test_id", "period_type", "period"], how="left",
    )
    table["n_obs"] = table["n_obs"].fillna(0).astype(int)
    extreme_rows = []
    for test_id, cohort in daily.groupby("test_id", sort=False, observed=True):
        extreme_rows.append({"test_id": test_id, **_extreme_dates(cohort, count=5)})
    extremes = pd.DataFrame(extreme_rows, columns=[
        "test_id", "extreme_n", "remaining_n", "best_dates", "worst_dates",
        "mean_without_best", "mean_without_worst",
    ])
    return {
        "stability": table,
        "extreme_days": keys.merge(extremes, on="test_id", how="inner"),
        "group_sensitivity": _group_sensitivity(statistics, daily),
        "dedup_sensitivity": _dedup_sensitivity(statistics, state.get("correlations")),
        "exposure_diagnostics": _exposures(state),
    }
