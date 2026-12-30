"""Date-level return inference for overlapping cohorts, without scipy."""

import math
from statistics import NormalDist

import numpy as np
import pandas as pd

from .isolation import _calendar, _dates, _day, _nonnegative_integer


def _daily_returns(spec, inputs):
    as_of = _day(spec.get("as_of"), "as_of")
    frame = inputs.get("returns")
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique or not {"date", "return"}.issubset(frame):
        raise ValueError("returns requires unique columns date and return, optionally hypothesis and return_end_date")
    date = _dates(frame["date"], "returns.date")
    visible = frame.loc[date.le(as_of)].copy()
    end_column = "return_end_date" in visible
    unmatured = 0
    if end_column:
        end = _dates(visible["return_end_date"], "returns.return_end_date", nullable=True)
        if end.lt(visible["date"]).any():
            raise ValueError("returns.return_end_date precedes observation")
        unmatured = int((~end.le(as_of)).sum())
        visible = visible.loc[end.le(as_of)].copy()
    if "hypothesis" not in visible:
        visible["hypothesis"] = "all"
    if not visible["hypothesis"].map(lambda value: isinstance(value, str) and bool(value)).all():
        raise ValueError("hypothesis labels must be non-empty strings")

    family = spec.get("hypotheses")
    if family is None:
        family = sorted(visible["hypothesis"].unique())
    elif (
        not isinstance(family, list)
        or not family
        or any(not isinstance(name, str) or not name for name in family)
        or len(set(family)) != len(family)
        or not set(visible["hypothesis"]).issubset(family)
    ):
        raise ValueError("hypotheses must list unique non-empty names covering the visible return rows")

    raw = pd.to_numeric(visible["return"], errors="raise").to_numpy(dtype=float, na_value=np.nan)
    finite = np.isfinite(raw)
    visible["return"] = raw
    observations = visible.loc[finite].copy()
    calendar = _calendar(inputs) if "calendar" in inputs else pd.DatetimeIndex(
        visible["date"].drop_duplicates().sort_values()
    )
    if not observations["date"].isin(calendar).all():
        raise ValueError("returns.date contains observations outside calendar")
    positions = calendar.get_indexer(observations["date"])
    end_positions = positions
    if end_column and "calendar" in inputs and len(observations):
        end_positions = calendar.get_indexer(observations["return_end_date"])
        if (end_positions < 0).any():
            raise ValueError("returns.return_end_date contains endpoints outside calendar")
    observations["session"] = positions
    # Close-to-close intervals ending at session j share no return increments
    # with intervals beginning at the same close. The maximum span is a safe
    # upper bound on how many lagged cohort means may share increments.
    observations["overlap_lags"] = np.maximum(end_positions - positions - 1, 0)
    daily = observations.groupby(["hypothesis", "date", "session"], as_index=False).agg(
        value=("return", "mean"),
        n_rows=("return", "size"),
        overlap_lags=("overlap_lags", "max"),
    )
    warnings = []
    if unmatured:
        warnings.append("Returns with missing or post-cutoff endpoints were excluded.")
    if not finite.all():
        warnings.append("Non-finite return rows were excluded.")
    return daily, family, warnings


def _hac_se(values, positions, lags):
    centered = values - values.mean()
    n = len(centered)
    long_run_sum = float(centered @ centered)
    for lag in range(1, lags + 1):
        earlier_positions = positions - lag
        matches = np.searchsorted(positions, earlier_positions)
        paired = positions[matches] == earlier_positions
        cross_product = float(centered[paired] @ centered[matches[paired]])
        long_run_sum += 2 * (1 - lag / (lags + 1)) * cross_product
    return math.sqrt(max(long_run_sum, 0.0)) / n


def _holm(rows):
    # Keep untestable planned hypotheses in the family as conservative p=1.
    ordered = sorted(
        (row for row in rows if row["p_value"] is not None),
        key=lambda row: row["p_value"],
    )
    adjusted = 0.0
    for rank, row in enumerate(ordered):
        adjusted = max(adjusted, min(1.0, (len(rows) - rank) * row["p_value"]))
        row["holm_p_value"] = adjusted


def date_statistics(spec, inputs):
    """Estimate a date-weighted mean with Bartlett HAC and Holm-adjusted tests."""
    min_dates = _nonnegative_integer(spec.get("min_dates", 20), "min_dates")
    if min_dates < 3:
        raise ValueError("min_dates must be at least 3")
    alpha = spec.get("alpha", 0.05)
    if type(alpha) not in (float, int) or not 0 < alpha < 1:
        raise ValueError("alpha must be between zero and one")
    explicit_lags = spec.get("hac_lags")
    if explicit_lags is not None:
        explicit_lags = _nonnegative_integer(explicit_lags, "hac_lags")
    overlap = _nonnegative_integer(spec.get("overlap_sessions", 0), "overlap_sessions")
    daily, family, warnings = _daily_returns(spec, inputs)
    inferable_overlap = "return_end_date" in inputs["returns"] and "calendar" in inputs
    overlap_known = inferable_overlap or "overlap_sessions" in spec
    if "calendar" not in inputs and family:
        warnings.append("HAC lags use observed dates because no trading calendar was supplied.")
    if not overlap_known:
        warnings.append("Inference requires actual return endpoints and calendar or a declared overlap_sessions lag bound.")
    normal = NormalDist()
    critical = -normal.inv_cdf(alpha / 2)
    rows = []

    for hypothesis in family:
        cohort = daily.loc[daily["hypothesis"].eq(hypothesis)]
        values = cohort["value"].to_numpy(dtype=float)
        n = len(values)
        mean = float(values.mean()) if n else None
        sd = float(values.std(ddof=1)) if n >= 2 else None
        if n >= 2 and np.all(values == values[0]):
            sd = 0.0
        auto_lags = int(4 * (n / 100) ** (2 / 9)) if n else 0
        actual_overlap = int(cohort["overlap_lags"].max()) if n else 0
        lags = max(explicit_lags if explicit_lags is not None else auto_lags, overlap, actual_overlap)
        row = {
            "hypothesis": hypothesis,
            "n_dates": n,
            "mean_return": mean,
            "date_sd": sd,
            "standardized_mean": mean / sd if sd and math.isfinite(sd) else None,
            "hac_lags": lags,
            "status": "insufficient_dates",
            "hac_se": None,
            "ci_low": None,
            "ci_high": None,
            "p_value": None,
            "holm_p_value": None,
        }
        if not overlap_known:
            row["status"] = "unknown_overlap"
        elif n >= max(min_dates, 2 * (lags + 1)):
            se = _hac_se(values, cohort["session"].to_numpy(dtype=int), lags)
            row["status"] = "degenerate_variance"
            if se > 0 and math.isfinite(se) and sd and math.isfinite(sd):
                row.update(
                    status="ok",
                    hac_se=se,
                    ci_low=mean - critical * se,
                    ci_high=mean + critical * se,
                    p_value=math.erfc(abs(mean / se) / math.sqrt(2)),
                )
        rows.append(row)

    _holm(rows)
    for row in rows:
        p_value = row["holm_p_value"]
        row["significant"] = p_value <= alpha if p_value is not None else None
    return {
        "summary": {
            "method": "date-weighted Newey-West Bartlett HAC with normal approximation",
            "alpha": alpha,
            "min_dates": min_dates,
            "family_size": len(family),
            "hypotheses": rows,
        },
        "tables": {"daily_returns": daily, "statistics": pd.DataFrame(rows)},
        "warnings": warnings,
    }
