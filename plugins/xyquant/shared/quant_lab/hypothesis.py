"""Point-in-time monthly hypothesis and contemporaneous comparison studies."""
from __future__ import annotations

from functools import lru_cache
from math import isfinite

import numpy as np
import pandas as pd

from factor_lab_engine.calendar import (
    build_horizon_schedule, compute_forward_returns, select_rebalance_dates,
)

from .contracts import iso_date, json_copy
from .matching import match_controls
from .statistics import date_statistics


_KEYS = ["date", "stock_code"]
_OPERATORS = {"gt", "ge", "lt", "le", "eq", "ne", "between"}
_RANGE_ATOL = 1e-12
_TRANSFORMS = {"value", "rank", "change", "change_rank", "rank_change"}
_PERIOD_COLUMNS = [
    "date", "horizon", "entry_date", "return_end_date", "cohort",
    "universe_n", "unlisted_n", "listing_missing_n", "eligible_n",
    "condition_missing_n", "member_n", "valid_n", "immature_n",
    "missing_entry_n", "missing_exit_n", "missing_path_n", "mean_return",
]
_CONTRAST_COLUMNS = [
    "date", "horizon", "entry_date", "return_end_date", "contrast",
    "denominator_n", "valid_n", "return",
]
_OBSERVATION_COLUMNS = [
    "date", "stock_code", "horizon", "entry_date", "return_end_date",
    "status", "raw_return", "return",
]


def _dates(values, name, *, nullable=False):
    dates = pd.DatetimeIndex(pd.to_datetime(values, errors="raise"))
    known = dates.dropna()
    if dates.tz is not None or (dates.hasnans and not nullable) or not known.equals(known.normalize()):
        raise ValueError(f"{name} must contain timezone-naive session dates")
    return dates


def _date(value, name):
    return pd.Timestamp(iso_date(value, name))


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _table(inputs, name, columns, as_of, *, unique=None):
    source = inputs.get(name)
    if not isinstance(source, pd.DataFrame) or not source.columns.is_unique or not set(columns) <= set(source):
        raise ValueError(f"{name} requires columns {', '.join(columns)}")
    dates = _dates(source["date"], f"{name}.date")
    visible = dates <= as_of
    frame = source.loc[visible, columns].copy()
    frame["date"] = dates[visible]
    if "stock_code" in frame and not frame["stock_code"].map(_text).all():
        raise ValueError(f"{name}.stock_code must be a nonempty string")
    if unique is not None and frame.duplicated(unique).any():
        raise ValueError(f"{name} has duplicate keys: {', '.join(unique)}")
    return frame


def _finite(values):
    numeric = pd.to_numeric(values, errors="raise").astype(float)
    return numeric.where(np.isfinite(numeric))


def _disclosed(frame, name, as_of):
    disclosed = _dates(frame["available_date"], f"{name}.available_date", nullable=True)
    frame["available_date"] = disclosed
    unknown = int(frame["available_date"].isna().sum())
    visible = frame.loc[frame["available_date"].le(as_of)]
    return visible.sort_values(["date", "available_date"]), unknown


def _snapshot(frame, cutoff, column, max_age_days):
    visible = frame.loc[frame["date"].le(cutoff) & frame["available_date"].le(cutoff)]
    revision_keys = [*_KEYS, "available_date"]
    if visible.duplicated(revision_keys).any():
        visible = visible.drop_duplicates([*revision_keys, column])
        if visible.duplicated(revision_keys).any():
            raise ValueError(f"{column} has ambiguous observations/revisions visible on {cutoff.date()}")
    if max_age_days is not None:
        visible = visible.loc[(cutoff - visible["date"]).dt.days.le(max_age_days)]
    # Each panel contains one factor or industry series. The sort order is
    # observation date first and availability date second.
    last = visible.drop_duplicates("stock_code", keep="last")
    return last.set_index("stock_code")[column]


def _valid_threshold(value, operator):
    if operator != "between":
        return _number(value)
    return (
        isinstance(value, list) and len(value) == 2
        and all(map(_number, value)) and value[0] <= value[1]
    )


def _validate_condition(name, condition):
    allowed = {"factor", "technical", "transform", "lookback", "rank_direction",
               "max_age_days", "threshold", "thresholds", "op", "groups"}
    if not isinstance(condition, dict) or condition.keys() - allowed:
        raise ValueError(f"invalid condition {name}")
    if ("factor" in condition) == ("technical" in condition):
        raise ValueError(f"condition {name} must specify exactly one of factor or technical")
    technical = "technical" in condition
    transform = condition.get("transform", "value")
    if transform not in _TRANSFORMS or (technical and transform not in {"value", "rank"}):
        raise ValueError(f"invalid transform for condition {name}")
    if technical and condition["technical"] not in {"momentum", "close_to_sma", "pullback"}:
        raise ValueError(f"invalid technical feature for condition {name}")
    if not technical and not _text(condition["factor"]):
        raise ValueError(f"condition {name} requires a factor name")
    if technical or transform in {"change", "change_rank", "rank_change"}:
        if type(condition.get("lookback")) is not int or condition["lookback"] < 1:
            raise ValueError(f"positive lookback required for condition {name}")
    operator = condition.get("op", "gt")
    if operator not in _OPERATORS:
        raise ValueError(f"invalid operator for condition {name}")
    if not _valid_threshold(condition.get("threshold"), operator):
        if operator == "between":
            raise ValueError(f"between requires two finite ordered threshold bounds for condition {name}")
        raise ValueError(f"finite threshold required for condition {name}")
    thresholds = condition.get("thresholds", [])
    if not isinstance(thresholds, list) or not all(_valid_threshold(value, operator) for value in thresholds):
        raise ValueError(f"invalid thresholds for condition {name} with operator {operator}")
    if "groups" in condition and (type(condition["groups"]) is not int or not 2 <= condition["groups"] <= 20):
        raise ValueError(f"groups must be an integer from 2 through 20 for condition {name}")
    if condition.get("rank_direction", "high") not in {"high", "low"}:
        raise ValueError(f"invalid rank_direction for condition {name}")
    age = condition.get("max_age_days")
    if age is not None and (technical or type(age) is not int or age < 0):
        raise ValueError(f"invalid max_age_days for condition {name}")


def _percentile(values, direction="high"):
    return values.rank(method="average", pct=True, ascending=direction == "high")


def _technical(condition, prices, pos, codes):
    lookback = condition["lookback"]
    feature = condition["technical"]
    # Momentum counts elapsed sessions. SMA and pullback count closes,
    # including the signal close.
    window_size = lookback + 1 if feature == "momentum" else lookback
    start = pos + 1 - window_size
    if start < 0:
        return pd.Series(np.nan, index=codes)
    window = prices.iloc[start:pos + 1].reindex(columns=codes)
    if feature == "pullback":
        denominator = window.max()
    elif feature == "close_to_sma":
        denominator = window.mean()
    else:
        denominator = window.iloc[0]
    return (window.iloc[-1] / denominator - 1).where(window.notna().all())


def _condition_values(condition, factor_snapshot, prices, pos, codes, past_ranks):
    transform = condition.get("transform", "value")
    direction = condition.get("rank_direction", "high")
    if "technical" in condition:
        value = _technical(condition, prices, pos, codes)
    else:
        factor = condition["factor"]
        age = condition.get("max_age_days")
        value = factor_snapshot(factor, prices.index[pos], age).reindex(codes)
        if transform in {"change", "change_rank", "rank_change"}:
            previous = pos - condition["lookback"]
            if previous < 0:
                return pd.Series(np.nan, index=codes)
            if transform == "rank_change":
                return _percentile(value, direction) - past_ranks(previous).reindex(codes)
            value = value - factor_snapshot(factor, prices.index[previous], age).reindex(codes)
    value = value.where(np.isfinite(value))
    return _percentile(value, direction) if transform in {"rank", "change_rank"} else value


def _predicate(values, condition, threshold):
    operator = condition.get("op", "gt")
    if operator == "between":
        low, high = threshold
        comparison = values.between(low - _RANGE_ATOL, high + _RANGE_ATOL)
    else:
        comparison = getattr(values, operator)(threshold)
    return comparison.astype("boolean").where(values.notna())


def _cohorts(signals, conditions, combination):
    masks = {"pool": pd.Series(True, index=signals.index, dtype="boolean")}
    for name, condition in conditions.items():
        values = signals[f"{name}_value"]
        masks[name] = signals[name]
        for index, threshold in enumerate(condition.get("thresholds", []), start=1):
            masks[f"{name}_threshold_{index}"] = _predicate(values, condition, threshold)
        if "groups" in condition:
            count = condition["groups"]
            ranks = _percentile(values)
            groups = np.ceil(ranks * count)
            for index in range(1, count + 1):
                masks[f"{name}_group_{index}"] = groups.eq(index).astype("boolean").where(values.notna())
    a = masks["A"]
    if "B" not in masks:
        masks["neither"] = ~a
        return masks
    b = masks["B"]
    both_known = a.notna() & b.notna()
    masks.update(
        intersection=(a & b).where(both_known),
        A_only=(a & ~b).where(both_known),
        B_only=(~a & b).where(both_known),
        neither=(~a & ~b).where(both_known),
    )
    masks["combined"] = (a | b if combination == "any" else a & b).where(both_known)
    return masks


def _matching(spec, candidates):
    frame = (
        pd.concat(candidates, ignore_index=True) if candidates else
        pd.DataFrame(columns=["date", "stock_code", "role", "cap", "industry"])
    )
    return match_controls(
        {"as_of": spec["as_of"], "max_cap_ratio": spec["matching"].get("max_cap_ratio", 1.5)},
        {"candidates": frame},
    )["tables"]


def _outcomes(row, codes, prices, forward, clip):
    date, entry, exit_ = row.signal_date, row.entry_date, row.return_end_date
    raw = forward.reindex(codes)
    status = pd.Series("valid", index=codes)
    if not row.is_mature:
        status[:] = "immature"
    else:
        window = prices.loc[entry:exit_].reindex(columns=codes)
        status.loc[raw.isna()] = "missing_path"
        status.loc[~window.notna().all()] = "missing_path"
        status.loc[window.iloc[-1].isna()] = "missing_exit"
        status.loc[window.iloc[0].isna()] = "missing_entry"
    raw = raw.where(status.eq("valid"))
    values = raw.clip(*clip) if clip is not None else raw
    outcome = pd.DataFrame({
        "date": pd.Timestamp(date), "stock_code": codes, "horizon": row.horizon,
        "entry_date": pd.Timestamp(entry), "return_end_date": pd.Timestamp(exit_),
        "status": status, "raw_return": raw, "return": values,
    }, index=codes)
    return outcome.astype({
        "date": "datetime64[ns]", "entry_date": "datetime64[ns]", "return_end_date": "datetime64[ns]",
    })


def _period_rows(outcome, masks, base):
    rows = []
    for cohort, mask in masks.items():
        selected = outcome.loc[mask.fillna(False)]
        counts = selected["status"].value_counts()
        rows.append((
            *base[:4], cohort, *base[4:], len(mask), int(mask.isna().sum()),
            len(selected), counts.get("valid", 0), counts.get("immature", 0),
            counts.get("missing_entry", 0), counts.get("missing_exit", 0),
            counts.get("missing_path", 0), selected["return"].mean(),
        ))
    return rows


def _contrast_rows(periods, outcome, pairs, masks, base):
    means = {row[4]: row[-1] for row in periods}
    counts = {row[4]: row[10:12] for row in periods}
    base = base[:4]
    rows = []
    for name in masks:
        if name == "pool":
            continue
        denominator, valid = counts[name]
        rows.append((*base, f"{name}_minus_pool", denominator, valid, means[name] - means["pool"]))
    if "intersection" in masks:
        cells = ["intersection", "A_only", "B_only", "neither"]
        denominator, valid = (min(counts[name][i] for name in cells) for i in (0, 1))
        rows.append((*base, "interaction", denominator, valid,
                     means["intersection"] - means["A_only"] - means["B_only"] + means["neither"]))
    if pairs is not None:
        values = outcome["return"]
        treated = values.reindex(pairs["treated_code"]).to_numpy()
        controls = values.reindex(pairs["control_code"]).to_numpy()
        spread = pd.Series(treated - controls)
        rows.append((*base, "matched_spread", len(pairs), int(spread.count()), spread.mean()))
    return rows


def _annual(frame, key, value, denominator):
    return frame.assign(year=frame["date"].dt.year).groupby(
        ["year", "horizon", key], as_index=False, sort=True,
    ).agg(
        mean_return=(value, "mean"), signal_dates=("date", "size"),
        valid_dates=(value, "count"), denominator_n=(denominator, "sum"),
        valid_n=("valid_n", "sum"),
    )


def _inference(spec, contrasts, calendar, tables, warnings):
    sample = contrasts.assign(hypothesis=(
        contrasts["contrast"] + "/h" + contrasts["horizon"].astype(str)
    ))[["date", "return", "hypothesis", "return_end_date"]]
    tables["statistics_input"] = sample
    if sample.empty:
        return
    result = date_statistics(
        {"as_of": spec["as_of"], "hypotheses": sorted(sample["hypothesis"].unique())},
        {"returns": sample, "calendar": calendar},
    )
    tables.update({f"statistics.{name}": table for name, table in result["tables"].items()})
    warnings.extend(result["warnings"])


def run_hypothesis(spec, inputs):
    """Run one A condition or an A/B hypothesis using signal-time data only.

    A pullback uses the current close divided by the highest close in
    `lookback` consecutive sessions including the signal day, minus one.
    Missing closes anywhere in the window leave the feature unknown.
    The `between` operator uses inclusive [low, high] bounds with a
    1e-12 absolute tolerance for floating-point comparisons.
    """
    result, _ = _run_hypothesis(spec, inputs)
    return result


def _run_hypothesis(spec, inputs, *, calendar=None):
    """Return the hypothesis and its validated, calendar-aligned close matrix."""
    spec = json_copy(spec)
    if not isinstance(spec, dict):
        raise ValueError("spec must be a JSON object")
    as_of = _date(spec.get("as_of"), "as_of")
    conditions = spec.get("conditions")
    if not isinstance(conditions, dict) or set(conditions) not in ({"A"}, {"A", "B"}):
        raise ValueError("conditions must contain A and optionally B")
    conditions = {name: conditions[name] for name in sorted(conditions)}
    for name, condition in conditions.items():
        _validate_condition(name, condition)
    combination = spec.get("combine", "all")
    frequency = spec.get("frequency", "monthly")
    if combination not in {"all", "any"} or frequency not in {"monthly", "daily"}:
        raise ValueError("combine must be all/any and frequency monthly/daily")
    horizons = spec.get("horizons", [5, 20, 60, 120])
    if not isinstance(horizons, list) or not horizons or any(type(h) is not int or h < 1 for h in horizons):
        raise ValueError("horizons must contain positive session counts")
    horizons = sorted(set(horizons))
    clip = spec.get("return_clip")
    if clip is not None and (not isinstance(clip, list) or len(clip) != 2
                             or not all(map(_number, clip)) or clip[0] >= clip[1]):
        raise ValueError("return_clip must contain increasing finite bounds")
    matching = spec.get("matching")
    if matching is not None and (
        not isinstance(matching, dict) or matching.keys() - {"cap_factor", "max_cap_ratio", "max_age_days"}
        or not _text(matching.get("cap_factor"))
        or ("max_age_days" in matching and
            (type(matching["max_age_days"]) is not int or matching["max_age_days"] < 0))
    ):
        raise ValueError("matching needs cap_factor and accepts max_cap_ratio, max_age_days")

    if calendar is None:
        calendar = _table(inputs, "calendar", ["date"], as_of, unique=["date"])
    axis = pd.DatetimeIndex(calendar["date"]).sort_values()
    if axis.empty:
        raise ValueError("calendar has no sessions at or before as_of")
    start = _date(spec.get("start", axis[0].date().isoformat()), "start")
    requested_end = _date(spec.get("end", spec["as_of"]), "end")
    if start > requested_end:
        raise ValueError("start must be at or before end")
    end = min(requested_end, as_of)
    dates = axis.strftime("%Y-%m-%d").tolist()
    through = axis[-1]
    if "calendar_through" in spec:
        through = _date(spec["calendar_through"], "calendar_through")
        if not axis[-1] <= through <= as_of:
            raise ValueError("calendar_through must cover the last visible session and be at or before as_of")
    else:
        month_end = axis[-1] + pd.offsets.MonthEnd(0)
        if month_end <= as_of and axis[-1] >= pd.offsets.BDay().rollback(month_end):
            through = month_end
    scheduled = select_rebalance_dates(
        dates, start.date().isoformat(), end.date().isoformat(), frequency,
        calendar_through=through.date().isoformat(),
    ) if start <= end else []
    universe = _table(inputs, "universe", _KEYS, as_of, unique=_KEYS)
    prices = _table(inputs, "prices", _KEYS + ["adj_close", "listed"], as_of, unique=_KEYS)
    if not prices["date"].isin(axis).all() or not universe["date"].isin(axis).all():
        raise ValueError("prices and universe dates must belong to calendar")
    if not prices["listed"].dropna().map(lambda value: isinstance(value, (bool, np.bool_))).all():
        raise ValueError("prices.listed must be boolean or missing")
    prices["listed"] = prices["listed"].astype("boolean")
    warnings = []
    if not scheduled:
        warnings.append("No completed signal dates in study interval.")
    factor_names = {rule["factor"] for rule in conditions.values() if "factor" in rule}
    if matching is not None:
        factor_names.add(matching["cap_factor"])
    factors = {}
    if factor_names:
        frame = _table(inputs, "factors", _KEYS + ["factor", "value", "available_date"], as_of)
        frame, unknown = _disclosed(frame.loc[frame["factor"].isin(factor_names)].copy(), "factors", as_of)
        if unknown:
            warnings.append(f"Excluded {unknown} factor rows with unknown availability.")
        frame["value"] = _finite(frame["value"])
        factors = {name: frame.loc[frame["factor"].eq(name)] for name in factor_names}
    if matching is not None:
        industry, unknown = _disclosed(
            _table(inputs, "industries", _KEYS + ["industry", "available_date"], as_of),
            "industries", as_of,
        )
        if unknown:
            warnings.append(f"Excluded {unknown} industry rows with unknown availability.")

    listed = prices.pivot(index="date", columns="stock_code", values="listed").reindex(axis)
    close = _finite(prices["adj_close"])
    prices["adj_close"] = close.where(prices["listed"] & close.gt(0))
    wide = prices.pivot(index="date", columns="stock_code", values="adj_close").reindex(axis)
    memberships = {
        date: pd.Index(sorted(group["stock_code"]), name="stock_code")
        for date, group in universe.groupby("date")
    }
    empty_codes = pd.Index([], dtype=object, name="stock_code")

    def eligibility(date):
        universe_codes = memberships.get(date, empty_codes)
        listing = listed.loc[date].reindex(universe_codes).astype("boolean")
        return listing.index[listing.fillna(False)], len(listing), int(listing.eq(False).sum()), int(listing.isna().sum())

    # Reuse raw snapshots across conditions and matching within this run.
    # Ranks still use each signal's own eligible pool. Bound retained dates
    # for studies with long calendars or changing lookback windows.
    @lru_cache(maxsize=8)
    def factor_snapshot(factor, cutoff, max_age_days):
        return _snapshot(factors[factor], cutoff, "value", max_age_days)

    by_date = {}
    signal_frames = []
    match_candidates = []
    for date in pd.to_datetime(scheduled):
        codes, *coverage = eligibility(date)
        pos = axis.get_loc(date)
        signals = pd.DataFrame(index=codes)
        for name, condition in conditions.items():
            def historical_rank(previous):
                past_date = axis[previous]
                past_codes = eligibility(past_date)[0]
                value = factor_snapshot(
                    condition["factor"], past_date, condition.get("max_age_days"),
                ).reindex(past_codes)
                return _percentile(value, condition.get("rank_direction", "high"))

            values = _condition_values(condition, factor_snapshot, wide, pos, codes, historical_rank)
            signals[f"{name}_value"] = values
            signals[name] = _predicate(values, condition, condition["threshold"])
        masks = _cohorts(signals, conditions, combination)
        by_date[date] = (masks, coverage)
        signal_frames.append(signals.assign(date=date).reset_index())
        if matching is not None:
            treatment = masks["combined"] if "B" in conditions else masks["A"]
            control = masks["neither"]
            candidates = pd.DataFrame({"role": "control"}, index=codes)
            candidates.loc[treatment.fillna(False), "role"] = "treated"
            candidates = candidates.loc[(treatment | control).fillna(False)].copy()
            candidates["industry"] = _snapshot(industry, date, "industry", None).reindex(candidates.index)
            candidates["cap"] = factor_snapshot(
                matching["cap_factor"], date, matching.get("max_age_days", 0),
            ).reindex(candidates.index)
            match_candidates.append(candidates.assign(date=date).reset_index())

    tables = _matching(spec, match_candidates) if matching is not None else {}
    match_dates = (
        {date: pairs for date, pairs in tables["matches"].groupby("date")}
        if matching is not None else {}
    )
    no_pairs = pd.DataFrame(columns=["treated_code", "control_code"])
    period_rows, contrast_rows, observations = [], [], []
    wide.index = dates
    for horizon in horizons:
        schedule = build_horizon_schedule(dates, scheduled, horizon, execution_mode="next_close_to_close")
        forward = compute_forward_returns(wide, schedule)
        for row in schedule.itertuples(index=False):
            date = pd.Timestamp(row.signal_date)
            masks, coverage = by_date[date]
            outcome = _outcomes(row, masks["pool"].index, wide, forward.loc[row.signal_date], clip)
            base = (date, horizon, pd.Timestamp(row.entry_date), pd.Timestamp(row.return_end_date), *coverage)
            periods = _period_rows(outcome, masks, base)
            period_rows.extend(periods)
            pairs = match_dates.get(date, no_pairs) if matching is not None else None
            contrast_rows.extend(_contrast_rows(periods, outcome, pairs, masks, base))
            observations.append(outcome)
    wide.index = axis
    tables["signals"] = pd.concat(signal_frames, ignore_index=True) if signal_frames else pd.DataFrame(
        columns=_KEYS + [field for name in conditions for field in (f"{name}_value", name)],
    )
    tables["observations"] = pd.concat(observations, ignore_index=True) if observations else pd.DataFrame(
        columns=_OBSERVATION_COLUMNS,
    )
    periods = pd.DataFrame(period_rows, columns=_PERIOD_COLUMNS)
    contrasts = pd.DataFrame(contrast_rows, columns=_CONTRAST_COLUMNS)
    for frame in (periods, contrasts):
        frame["date"] = pd.to_datetime(frame["date"])
    tables.update(
        periods=periods, contrasts=contrasts,
        annual=_annual(periods, "cohort", "mean_return", "member_n"),
        annual_contrasts=_annual(contrasts, "contrast", "return", "denominator_n"),
    )
    _inference(spec, contrasts, calendar, tables, warnings)
    pool = periods.loc[periods["cohort"].eq("pool")]
    coverage = [
        {
            "horizon": horizon,
            "dates_with_returns": int(days["valid_n"].gt(0).sum()),
            "eligible_rows": int(days["eligible_n"].sum()),
            "valid_rows": int(days["valid_n"].sum()),
            "immature_rows": int(days["immature_n"].sum()),
        }
        for horizon, days in pool.groupby("horizon", sort=True)
    ]
    return {
        "summary": {
            "as_of": spec["as_of"], "execution": "next_close_to_close", "frequency": frequency,
            "horizons": horizons, "signal_dates": len(scheduled), "combine": combination,
            "conditions": conditions, "return_clip": clip, "matching": matching,
            "coverage": coverage, "matched_pairs": int(len(tables["matches"])) if matching is not None else None,
        },
        "tables": tables, "warnings": warnings,
    }, wide
