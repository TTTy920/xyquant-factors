"""Point-in-time samples and isolated future outcomes for pattern research."""

import numpy as np
import pandas as pd

from .contracts import iso_date

try:
    from ..factor_lab_engine import build_horizon_schedule, compute_forward_returns
except ImportError:
    from factor_lab_engine import build_horizon_schedule, compute_forward_returns


KEYS = ["date", "stock_code"]


def day(value, name):
    return pd.Timestamp(iso_date(value, name))


def factor_ids(value):
    if not isinstance(value, list) or not value or any(
        not isinstance(name, str) or not name.strip() for name in value
    ):
        raise ValueError("factor_ids must be a nonempty list of factor names")
    if len(value) != len(set(value)):
        raise ValueError("factor_ids contains duplicate names")
    return value


def _dates(series, name, *, allow_missing=False):
    if not pd.api.types.is_datetime64_any_dtype(series) or isinstance(
        series.dtype, pd.DatetimeTZDtype
    ):
        if series.empty:
            return pd.to_datetime(series)
        raise ValueError(f"{name} must contain timezone-naive daily Timestamps")
    if (not allow_missing and series.isna().any()) or not (
        series.dropna() == series.dropna().dt.normalize()
    ).all():
        raise ValueError(f"{name} must contain timezone-naive daily Timestamps")
    return series


def table(inputs, name, keys, end, *, start=None, extra=()):
    columns = [*keys, *extra]
    frame = inputs.get(name)
    if (
        not isinstance(frame, pd.DataFrame)
        or not frame.columns.is_unique
        or not set(columns).issubset(frame.columns)
    ):
        raise ValueError(f"{name} must be a DataFrame with columns {columns}")
    dates = _dates(frame["date"], f"{name}.date")
    take = dates <= end
    if start is not None:
        take &= dates >= start
    result = frame.loc[take, columns].copy()
    result["date"] = dates.loc[take].array
    if result[keys].isna().any().any() or (name != "factors" and result.duplicated(keys).any()):
        raise ValueError(f"{name} contains duplicate or missing keys {keys}")
    for column in ("stock_code", "factor"):
        if column in keys and not result[column].map(
            lambda value: isinstance(value, str) and bool(value.strip())
        ).all():
            raise ValueError(f"{name}.{column} must contain nonempty strings")
    return result


def _reported_selection_dates(inputs, selected, calendar, start, end):
    """A coverage row overrides the legacy inference from a nonempty list."""
    reported = pd.DatetimeIndex(selected["date"].unique())
    if "selection_status" not in inputs:
        return reported
    status = table(inputs, "selection_status", ["date"], end, start=start, extra=("known",))
    if not status["date"].isin(calendar).all():
        raise ValueError("selection_status contains dates outside calendar")
    if not status["known"].dropna().map(lambda value: isinstance(value, (bool, np.bool_))).all():
        raise ValueError("selection_status.known must be boolean or missing")
    confirmed = status.loc[status["known"].eq(True).fillna(False), "date"]
    return reported.difference(status["date"]).union(confirmed)


def same_pool_features(inputs, start, end, ids, selection_mode=None):
    calendar = table(inputs, "calendar", ["date"], end, start=start)
    calendar = calendar["date"].sort_values()
    pool = table(inputs, "universe", KEYS, end, start=start)
    if not pool["date"].isin(calendar).all():
        raise ValueError("universe contains dates outside calendar")

    selected = None
    if selection_mode:
        selected = table(inputs, "selections", KEYS, end, start=start)
        reported = selected["date"]
        if selection_mode == "recommendations":
            reported = _reported_selection_dates(inputs, selected, calendar, start, end)
            selected = selected.loc[selected["date"].isin(reported)]
        pool = pool.loc[pool["date"].isin(reported)]
        checked = selected.merge(pool, on=KEYS, how="left", indicator=True)
        if checked["_merge"].ne("both").any():
            raise ValueError("selections contains stocks outside the same-date universe")

    index = pd.MultiIndex.from_frame(pool.sort_values(KEYS))
    factor_keys = [*KEYS, "factor"]
    factors = table(inputs, "factors", factor_keys, end, start=start,
                    extra=("value", "available_date"))
    factors = factors.loc[factors["factor"].isin(ids)].merge(pool, on=KEYS)
    available = _dates(factors["available_date"], "factors.available_date", allow_missing=True)
    # The pool join binds each observation to its own signal date.
    factors = factors.loc[available.le(factors["date"])].copy()
    numeric = pd.to_numeric(factors["value"], errors="raise").astype(float)
    factors["value"] = numeric.where(np.isfinite(numeric))
    revision_keys = [*factor_keys, "available_date"]
    factors = factors.drop_duplicates([*revision_keys, "value"])
    if factors.duplicated(revision_keys).any():
        raise ValueError("Conflicting factor values at the same visible available_date")
    factors = factors.sort_values(revision_keys).drop_duplicates(factor_keys, keep="last")
    raw = factors.pivot(index=KEYS, columns="factor", values="value").reindex(
        index=index, columns=ids
    )
    ranks = raw.groupby(level="date", sort=False).rank(method="average", pct=True)
    return calendar, raw, ranks, selected


def preference_labels(index, selections):
    selected = pd.MultiIndex.from_frame(selections[KEYS])
    return pd.DataFrame({"label": index.isin(selected).astype(float)}, index=index)


def future_labels(inputs, calendar, index, start, end, horizon, threshold):
    prices = table(inputs, "prices", KEYS, end, start=start, extra=("adj_close", "listed"))
    if index.empty:
        return pd.DataFrame({
            "label": pd.Series(dtype=float), "forward_return": pd.Series(dtype=float),
            "entry_date": pd.Series(dtype="datetime64[ns]"),
            "return_end_date": pd.Series(dtype="datetime64[ns]"),
            "label_status": pd.Series(dtype=str),
        }, index=index)
    dates = calendar.dt.strftime("%Y-%m-%d").tolist()
    observations = index.get_level_values("date").unique().strftime("%Y-%m-%d").tolist()
    schedule = build_horizon_schedule(dates, observations, horizon, execution_mode="next_close_to_close")

    prices["date"] = prices["date"].dt.strftime("%Y-%m-%d")
    prices = prices.loc[
        prices["date"].isin(dates) & prices["stock_code"].isin(index.get_level_values("stock_code"))
    ]
    prices["adj_close"] = pd.to_numeric(prices["adj_close"], errors="raise").astype(float)
    prices["adj_close"] = prices["adj_close"].where(prices["listed"].eq(True))
    price_wide = prices.pivot(index="date", columns="stock_code", values="adj_close")
    returns = compute_forward_returns(price_wide, schedule)
    returns.index = pd.to_datetime(returns.index)
    returns.index.name = "date"
    outcome = returns.stack(future_stack=True).reindex(index)
    labels = pd.DataFrame(
        {"label": outcome.ge(threshold).astype(float).where(outcome.notna()),
         "forward_return": outcome},
        index=index,
    )
    dates_by_signal = schedule.set_index(pd.to_datetime(schedule["signal_date"]))
    signal_dates = index.get_level_values("date")
    for column in ("entry_date", "return_end_date"):
        labels[column] = pd.to_datetime(signal_dates.map(dates_by_signal[column]))
    mature = signal_dates.map(dates_by_signal["is_mature"])
    labels["label_status"] = np.select(
        [outcome.notna(), mature], ["observed", "missing_price"], default="immature"
    )
    return labels
