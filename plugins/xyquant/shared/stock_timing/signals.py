"""Point-in-time rules over daily stock timing indicators."""

from collections.abc import Mapping
from numbers import Real
import operator

import numpy as np
import pandas as pd


_KEYS = ["date", "stock_code"]
_CLOSE_TIME = pd.Timedelta(hours=15)
_OPS = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "=": operator.eq,
    "!=": operator.ne,
}


def _fields(obj, required, optional=()):
    if not isinstance(obj, Mapping) or not set(required) <= obj.keys() <= (
        set(required) | set(optional)
    ):
        raise ValueError(f"expected fields {required} with optional {optional}")


def _timestamps(values, label, *, dates=False, nullable=False):
    series = pd.to_datetime(values, errors="raise", format="mixed")
    if not pd.api.types.is_datetime64_any_dtype(series) or series.dt.tz is not None:
        raise ValueError(f"{label} must use timezone-naive timestamps")
    if not nullable and series.isna().any():
        raise ValueError(f"{label} cannot contain missing timestamps")
    if dates and (series.notna() & series.ne(series.dt.normalize())).any():
        raise ValueError(f"{label} must use session dates at midnight")
    return series


def _cutoff(as_of):
    stamp = pd.Timestamp(as_of)
    if pd.isna(stamp) or stamp.tz is not None:
        raise ValueError("as_of must be a timezone-naive date or timestamp")
    day = stamp.normalize()
    if day < stamp < day + _CLOSE_TIME:
        return day - pd.Timedelta(days=1)
    return day


def _panel(frame, required, cutoff, label):
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique:
        raise ValueError(f"{label} must be a DataFrame with unique columns")
    if missing := set(required).difference(frame.columns):
        raise ValueError(f"{label} is missing columns {sorted(missing)}")
    dates = _timestamps(frame["date"], f"{label}.date", dates=True)
    result = frame.loc[dates.le(cutoff)].copy().reset_index(drop=True)
    result["date"] = dates.loc[dates.le(cutoff)].reset_index(drop=True)
    if not result["stock_code"].map(lambda code: isinstance(code, str) and bool(code)).all():
        raise ValueError(f"{label}.stock_code must contain nonempty strings")
    if result.duplicated(_KEYS).any():
        raise ValueError(f"{label} must be unique on date and stock_code")
    return result.sort_values(_KEYS, ignore_index=True)


def _boolean(values, label):
    if not values.dropna().map(lambda value: isinstance(value, (bool, np.bool_))).all():
        raise ValueError(f"{label} must contain booleans or missing values")
    return values.astype("boolean")


def _numeric(values):
    return pd.to_numeric(values, errors="coerce").astype("float64").replace(
        [np.inf, -np.inf], np.nan
    )


def _number(value):
    if type(value) is bool or not isinstance(value, Real) or not np.isfinite(value):
        raise ValueError("rule values must be finite JSON numbers")
    return float(value)


def _codes(values):
    if not isinstance(values, list) or not all(isinstance(x, str) and x for x in values):
        raise ValueError("stock_codes must be a JSON array of nonempty strings")
    return values


def _sessions(dates, calendar):
    if calendar is None:
        calendar = pd.DatetimeIndex(dates.unique()).sort_values()
    else:
        if not isinstance(calendar, (list, tuple, pd.Index)):
            raise ValueError("calendar must be a sequence of session dates")
        calendar = pd.DatetimeIndex(
            _timestamps(pd.Series(calendar, dtype=object), "calendar", dates=True)
        ).sort_values()
        if calendar.has_duplicates:
            raise ValueError("calendar must have unique dates")
    ordinal = calendar.get_indexer(dates)
    if (ordinal < 0).any():
        raise ValueError("calendar must include every evaluated indicator date")
    return pd.Series(ordinal, index=dates.index)


def _period_columns(rows, columns, period_rules, valid, adjacent):
    if not isinstance(period_rules, Mapping):
        raise ValueError("periods must map completed-marker columns to value columns")
    values = {}
    for marker, names in period_rules.items():
        _codes(names)
        if marker not in columns or not set(names) <= columns:
            raise ValueError(f"period {marker} references missing indicator columns")
        marked = _boolean(rows[marker], marker)
        completed = marked.fillna(False)
        # A new completion with missing data clears that value. A gap, invalid row,
        # or unknown completion marker clears the whole period state.
        boundary = completed | ~valid | ~adjacent | marked.isna()
        codes = rows["stock_code"]
        segment = boundary.groupby(codes).cumsum()
        for name in names:
            if name in values or name in {*_KEYS, "valid", "close", "listed", *period_rules}:
                raise ValueError(f"invalid or repeated period value column {name}")
            value = _numeric(rows[name]).where(completed & valid)
            values[name] = value.groupby([codes, segment]).ffill().where(valid)
    return values


def _factor_panel(factors, rows, cutoff):
    if factors is None:
        return pd.DataFrame(index=rows.index)
    snapshots = _panel(factors, [*_KEYS, "available_at"], cutoff, "factors")
    available = _timestamps(snapshots["available_at"], "factors.available_at", nullable=True)
    snapshots = snapshots.loc[available.le(snapshots["date"] + _CLOSE_TIME)]
    return snapshots.set_index(_KEYS).reindex(pd.MultiIndex.from_frame(rows[_KEYS])).set_axis(
        rows.index
    )


def _previous_members(rows, snapshot):
    if snapshot is None:
        return pd.Series(pd.NA, index=rows.index, dtype="boolean")
    _fields(snapshot, ("date", "stock_codes"), ("available_at",))
    dates = _timestamps(pd.Series([snapshot["date"]]), "previous_list.date", dates=True)
    available = _timestamps(
        pd.Series([snapshot.get("available_at", dates.iloc[0])]),
        "previous_list.available_at",
        nullable=True,
    ).iloc[0]
    known = rows["date"].gt(dates.iloc[0]) & (rows["date"] + _CLOSE_TIME).ge(available)
    return rows["stock_code"].isin(_codes(snapshot["stock_codes"])).astype("boolean").where(known)


def _technical(condition, get_indicator, previous):
    kind = condition["kind"]
    required = ("kind", "left", "direction" if kind == "cross" else "op")
    _fields(condition, required, ("name", "right", "value", "right_lag"))
    if ("right" in condition) == ("value" in condition):
        raise ValueError("technical conditions require exactly one of right and value")
    lag = condition.get("right_lag", 0)
    if type(lag) is not int or lag not in (0, 1) or (lag and "right" not in condition):
        raise ValueError("right_lag must be 0 or 1 and requires a right column when 1")
    left = get_indicator(condition["left"])
    if "right" in condition:
        right = get_indicator(condition["right"])
    else:
        right = pd.Series(_number(condition["value"]), index=left.index)
    if lag:
        right = previous(right)
    known = left.notna() & right.notna()
    if kind == "compare":
        op = _OPS.get(condition["op"])
        if op is None:
            raise ValueError("unsupported comparison operator")
        return op(left, right).astype("boolean").where(known)
    old_left, old_right = previous(left), previous(right)
    if condition["direction"] == "up":
        hit = left.gt(right) & old_left.le(old_right)
    elif condition["direction"] == "down":
        hit = left.lt(right) & old_left.ge(old_right)
    else:
        raise ValueError("cross direction must be up or down")
    return hit.astype("boolean").where(known & old_left.notna() & old_right.notna())


def _percentile(condition, snapshots, dates, pool):
    _fields(condition, ("kind", "factor", "op", "value"), ("name", "min_count", "direction"))
    factor = condition["factor"]
    if not isinstance(factor, str) or not factor or factor in {*_KEYS, "available_at"}:
        raise ValueError("factor must identify a fundamental value column")
    direction = condition.get("direction", "higher")
    minimum = condition.get("min_count", 1)
    threshold = _number(condition["value"])
    op = _OPS.get(condition["op"])
    if direction not in ("higher", "lower") or type(minimum) is not int or minimum < 1:
        raise ValueError("percentile requires higher/lower and a positive min_count")
    if op is None or not 0 <= threshold <= 100:
        raise ValueError("percentile requires a supported operator and a threshold in [0, 100]")
    values = snapshots.get(factor, pd.Series(np.nan, index=dates.index))
    sample = _numeric(values).where(pool.fillna(False))
    groups = sample.groupby(dates)
    count = groups.transform("count")
    score = 100 * groups.rank(method="average", ascending=direction == "higher", pct=True)
    hit = op(score, threshold).astype("boolean").where(score.notna() & count.ge(minimum))
    return hit, score, count


def screen(indicators, rules, *, as_of, factors=None):
    """Evaluate JSON-style rules and return each input row through the decision cutoff.

    Results are ordered by date and stock_code. ``matched`` uses nullable boolean
    logic and ``selected`` is always boolean. Observation mode exposes matches via
    ``matched`` and ``status='observed'`` while keeping ``selected=False``.
    An optional nullable ``listed`` column intersects the stated pool. Known
    listed rows can contribute factors even when the price observation is missing.
    """
    _fields(rules, ("conditions",), ("mode", "match", "pool", "calendar", "periods", "previous_list"))
    conditions = rules["conditions"]
    if not isinstance(conditions, list) or not conditions:
        raise ValueError("conditions must be a nonempty list")
    mode = rules.get("mode", "select")
    match = rules.get("match", "all")
    if mode not in ("select", "observe") or match not in ("all", "any"):
        raise ValueError("mode must be select/observe and match must be all/any")

    cutoff = _cutoff(as_of)
    rows = _panel(indicators, [*_KEYS, "close", "valid"], cutoff, "indicators")
    columns = set(rows.columns)
    pool = pd.Series(True, index=rows.index, dtype="boolean")
    if "pool" in rules:
        spec = rules["pool"]
        _fields(spec, (), ("column", "stock_codes"))
        if "column" in spec:
            pool = _boolean(rows[spec["column"]], spec["column"])
        if "stock_codes" in spec:
            pool &= rows["stock_code"].isin(_codes(spec["stock_codes"]))

    stated_pool = pool
    listing = _boolean(rows["listed"], "listed") if "listed" in rows else None
    if listing is not None:
        pool = pool & listing
    closes = _numeric(rows["close"])
    valid = _boolean(rows["valid"], "valid").fillna(False) & closes.gt(0)
    if listing is not None:
        valid &= listing.fillna(False)
    codes = rows["stock_code"]
    calendar = rules.get("calendar", indicators.attrs.get("calendar"))
    sessions = _sessions(rows["date"], calendar)
    adjacent = sessions.groupby(codes).diff().eq(1)
    linked = adjacent & valid & valid.groupby(codes).shift(fill_value=False)
    period_values = _period_columns(rows, columns, rules.get("periods", {}), valid, adjacent)
    snapshots = _factor_panel(factors, rows, cutoff)

    def get_indicator(name):
        if not isinstance(name, str) or name not in columns or name in {*_KEYS, "valid", "listed"}:
            raise ValueError(f"unknown or nonnumeric indicator column {name!r}")
        if name in period_values:
            return period_values[name]
        return _numeric(rows[name]).where(valid)

    def previous(values):
        return values.groupby(codes).shift().where(linked)

    hits = {}
    audit = {}
    for index, condition in enumerate(conditions, start=1):
        if not isinstance(condition, Mapping):
            raise ValueError("each condition must be an object")
        name = condition.get("name", f"condition_{index}")
        if not isinstance(name, str) or not name or name in hits:
            raise ValueError("condition names must be nonempty and unique")
        kind = condition.get("kind")
        if kind in ("compare", "cross"):
            hit = _technical(condition, get_indicator, previous)
        elif kind == "percentile":
            hit, score, count = _percentile(condition, snapshots, rows["date"], pool)
            audit[f"percentile_{name}"] = score
            audit[f"sample_count_{name}"] = count
        elif kind == "previous_list":
            _fields(condition, ("kind",), ("name",))
            hit = _previous_members(rows, rules.get("previous_list"))
        else:
            raise ValueError(f"unsupported condition kind {kind!r}")
        hits[name] = hit

    matched = pd.Series(match == "all", index=rows.index, dtype="boolean")
    for hit in hits.values():
        matched = (matched & hit) if match == "all" else (matched | hit)
    eligible = valid & pool.fillna(False)
    matched = matched.where(eligible)
    passed = matched.fillna(False).astype(bool)
    rejected = matched.eq(False).fillna(False)
    outside = pool.eq(False).fillna(False)
    status = pd.Series("pending", index=rows.index)
    status.loc[rejected] = "rejected"
    status.loc[passed] = "selected" if mode == "select" else "observed"
    status.loc[outside] = "out_of_pool"

    reason = pd.Series("", index=rows.index, dtype=object)
    for name, hit in hits.items():
        detail = hit.map({True: "pass", False: "fail"}).fillna("pending")
        reason += name + "=" + detail + "|"
    reason = reason.str.rstrip("|")
    reason.loc[~valid] = "invalid_observation"
    reason.loc[pool.isna()] = "unknown_pool_membership"
    reason.loc[outside] = "outside_pool"
    if listing is not None:
        in_stated_scope = stated_pool.fillna(False)
        reason.loc[in_stated_scope & listing.isna()] = "unknown_listing_status"
        reason.loc[in_stated_scope & listing.eq(False).fillna(False)] = "not_listed"
    audit.update(selected=passed & (mode == "select"), matched=matched, status=status, reason=reason)
    if collision := columns.intersection(audit):
        raise ValueError(f"indicators contain reserved output columns {sorted(collision)}")
    return rows.assign(**audit)
