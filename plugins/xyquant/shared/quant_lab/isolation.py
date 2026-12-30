"""Chronological physical slices with availability and outcome purging."""

from copy import deepcopy

import pandas as pd

from .contracts import iso_date


_PERIODS = ("train", "validation", "test")
_ENDPOINTS = ("label_end_date", "return_end_date", "end_date")
_REQUIRED_ENDPOINTS = {"labels": "label_end_date", "returns": "return_end_date"}


def _day(value, name):
    return pd.Timestamp(iso_date(value, name))


def _dates(series, name, *, nullable=False):
    if not pd.api.types.is_datetime64_any_dtype(series) or series.dt.tz is not None:
        raise ValueError(f"{name} must use timezone-free pandas Timestamps")
    present = series.dropna()
    if (not nullable and len(present) != len(series)) or not present.eq(present.dt.normalize()).all():
        raise ValueError(f"{name} must contain day-level dates" + (" or NaT" if nullable else ""))
    return series


def _nonnegative_integer(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _calendar(inputs):
    frame = inputs.get("calendar")
    if not isinstance(frame, pd.DataFrame) or "date" not in frame or not frame.columns.is_unique:
        raise ValueError("calendar requires a unique date column")
    dates = _dates(frame["date"], "calendar.date")
    if dates.duplicated().any():
        raise ValueError("calendar.date contains duplicate sessions")
    return pd.DatetimeIndex(dates.sort_values())


def _split_intervals(split, as_of):
    if not isinstance(split, dict):
        raise ValueError("split must contain train, validation and test intervals")
    intervals = {}
    previous_end = None
    for period in _PERIODS:
        bounds = split.get(period)
        if not isinstance(bounds, dict):
            raise ValueError(f"split.{period} requires start and end")
        start = _day(bounds.get("start"), f"split.{period}.start")
        end = _day(bounds.get("end"), f"split.{period}.end")
        if start > end or (previous_end is not None and start <= previous_end):
            raise ValueError("split intervals must be non-empty, disjoint and chronological")
        intervals[period] = (start, min(end, as_of))
        previous_end = end
    return intervals


def _slice_table(frame, name, sessions, start, end, extra_endpoints):
    date = _dates(frame["date"], f"{name}.date")
    scoped = frame.loc[date.between(start, end)].copy(deep=True)
    date = scoped["date"]

    # Outcome cohorts start on trading sessions. Availability dates can be on holidays.
    if not date.isin(sessions).all():
        raise ValueError(f"{name}.date contains observations outside calendar")
    available = pd.Series(True, index=scoped.index)
    if "available_date" in scoped:
        disclosure = _dates(scoped["available_date"], f"{name}.available_date", nullable=True)
        available = disclosure.le(end)

    mature = pd.Series(True, index=scoped.index)
    for endpoint in (*_ENDPOINTS, *extra_endpoints):
        if endpoint not in scoped:
            continue
        actual_end = _dates(scoped[endpoint], f"{name}.{endpoint}", nullable=True)
        if actual_end.lt(date).any():
            raise ValueError(f"{name}.{endpoint} precedes its observation date")
        # Check only the endpoints visible in this slice. Later endpoint dates
        # are purged without requiring a calendar that extends past the cutoff.
        within_period = actual_end.le(end)
        if not actual_end.loc[within_period].isin(sessions).all():
            raise ValueError(f"{name}.{endpoint} contains non-session dates")
        mature &= within_period

    result = scoped.loc[available & mature].reset_index(drop=True)
    for column in result:
        dtype = result[column].dtype
        if isinstance(dtype, pd.CategoricalDtype):
            result[column] = result[column].cat.remove_unused_categories()
        elif pd.api.types.is_object_dtype(dtype):
            result[column] = pd.Series([deepcopy(value) for value in result[column]], dtype=object)
    result.attrs.clear()
    return result, int((~available).sum()), int((available & ~mature).sum())


def split_inputs(spec, inputs):
    """Return independent period.table frames for the requested date partitions."""
    as_of = _day(spec.get("as_of"), "as_of")
    split = spec.get("split")
    intervals = _split_intervals(split, as_of)
    periods = spec.get("periods", list(_PERIODS))
    if (
        not isinstance(periods, list)
        or not periods
        or any(period not in _PERIODS for period in periods)
        or len(set(periods)) != len(periods)
    ):
        raise ValueError("periods must be a non-empty list of unique split periods")
    embargo = _nonnegative_integer(
        spec.get("embargo_sessions", split.get("embargo_sessions", 0)), "embargo_sessions"
    )
    if (
        "embargo_sessions" in spec
        and "embargo_sessions" in split
        and spec["embargo_sessions"] != split["embargo_sessions"]
    ):
        raise ValueError("conflicting embargo_sessions values")
    extra = split.get("endpoint_columns", {})
    if not isinstance(extra, dict) or any(
        name not in inputs
        or not isinstance(columns, list)
        or not columns
        or any(not isinstance(column, str) or not column or column == "date" for column in columns)
        for name, columns in extra.items()
    ):
        raise ValueError("split.endpoint_columns must map input table names to endpoint column lists")

    calendar = _calendar(inputs)
    for name, frame in inputs.items():
        if not isinstance(frame, pd.DataFrame) or "date" not in frame or not frame.columns.is_unique:
            raise ValueError(f"{name} requires a DataFrame with unique columns and date")
        required = list(extra.get(name, []))
        if name in _REQUIRED_ENDPOINTS:
            required.append(_REQUIRED_ENDPOINTS[name])
        if name == "factors":
            required.append("available_date")
        missing = set(required).difference(frame.columns)
        if missing:
            raise ValueError(f"{name} is missing required columns: {', '.join(sorted(missing))}")

    tables = {}
    summary = {"periods": {}, "embargo_sessions": embargo}
    for index, period in enumerate(_PERIODS):
        if period not in periods:
            continue
        start, end = intervals[period]
        sessions = calendar[(calendar >= start) & (calendar <= end)]
        if not len(sessions):
            raise ValueError(f"{period} contains no calendar sessions through as_of")
        embargoed = 0
        if index and embargo:
            previous_end = intervals[_PERIODS[index - 1]][1]
            excluded = calendar[calendar > previous_end][:embargo]
            embargoed = int(sessions.isin(excluded).sum())
            sessions = sessions[~sessions.isin(excluded)]
            if not len(sessions):
                raise ValueError(f"{period} contains no calendar sessions after embargo")
        effective_start = sessions[0] if embargoed else start
        period_summary = {
            "start": effective_start.date().isoformat(),
            "end": end.date().isoformat(),
            "embargoed_sessions": embargoed,
            "tables": {},
        }
        for name, frame in inputs.items():
            result, unavailable, purged = _slice_table(
                frame, name, sessions, effective_start, end, extra.get(name, [])
            )
            tables[f"{period}.{name}"] = result
            period_summary["tables"][name] = {
                "rows": len(result),
                "unavailable": unavailable,
                "purged_outcomes": purged,
            }
        summary["periods"][period] = period_summary

    warnings = [
        "Factor slices enforce disclosure by period end. Research steps must enforce disclosure at each decision date."
    ] if "factors" in inputs else []
    return {"summary": summary, "tables": tables, "warnings": warnings}
