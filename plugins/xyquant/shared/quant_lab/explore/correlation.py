"""A-pool cross-sectional feature redundancy diagnostics."""

from itertools import combinations

import numpy as np
import pandas as pd


KEYS = ["date", "stock_code"]
CORRELATION_COLUMNS = [
    "feature_a", "feature_b", "rank_correlation", "mean_abs_rank_correlation",
    "valid_dates", "paired_dates", "paired_rows", "either_valid_rows",
    "pair_coverage", "exact_duplicate", "redundancy",
]


def feature_panel(state):
    """Align the feature matrix to the A-pool and normalize missing values."""
    base = state["base_members"].loc[:, KEYS]
    features = state["feature_values"]
    panel = base.merge(features, how="left", on=KEYS, validate="one_to_one")
    columns = panel.columns.difference(KEYS, sort=False)
    panel[columns] = (
        panel[columns].apply(pd.to_numeric, errors="coerce")
        .astype(float).replace([np.inf, -np.inf], np.nan)
    )
    return panel


def requested_features(state, panel):
    if "feature_manifest" in state:
        return list(dict.fromkeys(item["feature"] for item in state["feature_manifest"]))
    return [name for name in panel.columns if name not in KEYS]


def _daily_spearman(matched, feature_x, feature_y, min_group_size):
    """Rerank after taking the same-day pairwise intersection."""
    if matched.empty:
        return pd.Series(dtype=float)
    dates = matched["date"]
    ranks = matched.groupby("date", sort=False)[[feature_x, feature_y]].rank()
    by_date = ranks.groupby(dates, sort=False)
    centered = ranks - by_date.transform("mean")
    x, y = centered[feature_x], centered[feature_y]
    products = pd.DataFrame({"xy": x * y, "xx": x * x, "yy": y * y})
    sums = products.groupby(dates, sort=False).sum()
    denominator = np.sqrt(sums["xx"] * sums["yy"])
    usable = (by_date.size() >= min_group_size) & (denominator > 0)
    return sums["xy"].div(denominator.where(usable)).clip(-1, 1).dropna()


def _correlation_table(panel, feature_names, threshold=0.9, min_group_size=3):
    rows = []
    for feature_x, feature_y in combinations(feature_names, 2):
        x, y = panel[feature_x], panel[feature_y]
        paired = x.notna() & y.notna()
        either_valid = x.notna() | y.notna()
        matched = panel.loc[paired, ["date", feature_x, feature_y]]
        paired_rows = len(matched)
        either_valid_rows = int(either_valid.sum())
        exact = paired_rows > 0 and paired_rows == either_valid_rows and x.equals(y)
        daily = _daily_spearman(matched, feature_x, feature_y, min_group_size)
        average = daily.mean()
        if exact:
            redundancy = "duplicate"
        elif daily.empty:
            redundancy = "insufficient"
        elif average >= threshold:
            redundancy = "positive"
        elif average <= -threshold:
            redundancy = "negative"
        else:
            redundancy = "none"
        rows.append({
            "feature_a": feature_x,
            "feature_b": feature_y,
            "rank_correlation": average,
            "mean_abs_rank_correlation": daily.abs().mean(),
            "valid_dates": len(daily),
            "paired_dates": matched["date"].nunique(),
            "paired_rows": paired_rows,
            "either_valid_rows": either_valid_rows,
            "pair_coverage": paired_rows / either_valid_rows if either_valid_rows else np.nan,
            "exact_duplicate": exact,
            "redundancy": redundancy,
        })
    return pd.DataFrame.from_records(rows, columns=CORRELATION_COLUMNS)


def evaluate_correlations(config, state):
    """Report pairwise rank similarity using A-membership and feature data only."""
    panel = feature_panel(state)
    available = [name for name in requested_features(state, panel) if name in panel]
    return {"correlations": _correlation_table(panel, available)}
