"""Close-confirmed technical indicators over contiguous stock-price history."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from math import isfinite
from numbers import Integral, Real

import numpy as np
import pandas as pd


_PRICE_COLUMNS = ("date", "stock_code", "close", "valid")
_FLAG_COLUMNS = ("trend_up", "trend_down", "breakout", "cross_up", "cross_down")
_FREQUENCIES = {"W": "W-FRI", "M": "M"}


@dataclass(frozen=True)
class IndicatorConfig:
    """Window lengths count contiguous bars of the requested timeframe."""

    ma_windows: tuple[int, ...] = (5, 10, 20, 60)
    ema_windows: tuple[int, ...] = (12, 26)
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    rsi_window: int = 14
    boll_window: int = 20
    boll_std: float = 2.0
    bias_window: int = 6
    roc_window: int = 12
    trend_windows: tuple[int, ...] = (5, 10, 20)
    drawdown_window: int = 20
    breakout_window: int = 20
    cross_windows: tuple[int, int] = (5, 20)

    def __post_init__(self):
        sequence_fields = ("ma_windows", "ema_windows", "trend_windows", "cross_windows")
        for name in sequence_fields:
            windows = tuple(getattr(self, name))
            for window in windows:
                _check_window(window, name)
            if len(set(windows)) != len(windows):
                raise ValueError(f"{name} must contain distinct windows")
            object.__setattr__(self, name, windows)
        for name in (
            "macd_fast", "macd_slow", "macd_signal", "rsi_window", "boll_window",
            "bias_window", "roc_window", "drawdown_window", "breakout_window",
        ):
            _check_window(getattr(self, name), name)
        if self.macd_fast >= self.macd_slow:
            raise ValueError("macd_fast must be smaller than macd_slow")
        if len(self.trend_windows) < 2 or tuple(sorted(self.trend_windows)) != self.trend_windows:
            raise ValueError("trend_windows must contain at least two increasing windows")
        if len(self.cross_windows) != 2 or self.cross_windows[0] >= self.cross_windows[1]:
            raise ValueError("cross_windows must contain an increasing pair")
        if (
            isinstance(self.boll_std, bool) or not isinstance(self.boll_std, Real)
            or not isfinite(self.boll_std) or self.boll_std <= 0
        ):
            raise ValueError("boll_std must be positive and finite")


def _check_window(value, name):
    if isinstance(value, bool) or not isinstance(value, Integral) or value < 1:
        raise ValueError(f"{name} requires positive integer windows")


def _session_dates(values, name):
    dates = pd.DatetimeIndex(pd.to_datetime(values, errors="raise"))
    if dates.tz is not None or dates.hasnans or not dates.equals(dates.normalize()):
        raise ValueError(f"{name} must contain timezone-naive session dates at midnight")
    return dates


def _calendar_for(frame, as_of, timeframe, trading_dates):
    if trading_dates is not None:
        calendar = _session_dates(trading_dates, "trading_dates").unique().sort_values()
        if not frame["date"].isin(calendar).all():
            raise ValueError("price dates must belong to trading_dates")
        return calendar
    start = frame["date"].min()
    end = as_of
    if timeframe in _FREQUENCIES:
        frequency = _FREQUENCIES[timeframe]
        start = start.to_period(frequency).start_time
        end = as_of.to_period(frequency).end_time.normalize()
    calendar = pd.bdate_range(start, end)
    if not frame["date"].isin(calendar).all():
        raise ValueError("non-weekday price dates require explicit trading_dates")
    return calendar


def _period_bars(frame, calendar, as_of, timeframe):
    frequency = _FREQUENCIES[timeframe]
    schedule = pd.Series(calendar, index=calendar.to_period(frequency)).groupby(level=0)
    last_session = schedule.max()
    expected_count = schedule.size()
    # If the calendar ends in an incomplete period, wait for the ordinary
    # period close. A later scheduled session certifies a shortened period.
    default_end = last_session.index.to_timestamp(how="end").normalize()
    default_end = pd.DatetimeIndex([pd.offsets.BDay().rollback(day) for day in default_end])
    complete = last_session.le(as_of) & (
        (last_session.index < last_session.index[-1]) | last_session.ge(default_end)
    )

    periods = frame["date"].dt.to_period(frequency)
    observed = frame["valid"].groupby([frame["stock_code"], periods], sort=False)
    counts = observed.sum()
    observed_periods = counts.index.get_level_values("date")
    counts = counts.loc[complete.reindex(observed_periods).to_numpy()]
    observed_periods = counts.index.get_level_values("date")
    bar_dates = last_session.reindex(observed_periods).to_numpy()
    bar_index = pd.MultiIndex.from_arrays(
        [counts.index.get_level_values("stock_code"), bar_dates], names=["stock_code", "date"]
    )
    bars = frame.set_index(["stock_code", "date"]).reindex(bar_index).reset_index()
    bars["valid"] = counts.to_numpy() == expected_count.reindex(observed_periods).to_numpy()
    return bars.loc[:, frame.columns], last_session.index.get_indexer(observed_periods)


def _seeded_ewm(values, window, alpha):
    """SMA seed on the first full window, then the recursive average."""
    seeded = pd.Series(np.nan, index=values.index)
    if len(values) >= window:
        seeded.iloc[window - 1] = values.iloc[:window].mean()
        seeded.iloc[window:] = values.iloc[window:]
    return seeded.ewm(alpha=alpha, adjust=False).mean()


def _ema(values, window):
    return _seeded_ewm(values, window, 2.0 / (window + 1))


def _flag(condition, ready):
    return condition.astype("boolean").where(ready)


def _segment_indicators(close, config, ma_windows, ema_windows):
    values = {}
    averages = {window: close.rolling(window).mean() for window in ma_windows}
    exponential = {window: _ema(close, window) for window in ema_windows}
    for window, average in averages.items():
        values[f"ma_{window}"] = average
    for window, average in exponential.items():
        values[f"ema_{window}"] = average

    dif = exponential[config.macd_fast] - exponential[config.macd_slow]
    dea = _ema(dif.dropna(), config.macd_signal).reindex(close.index)
    values["macd_dif"] = dif
    values["macd_dea"] = dea
    values["macd_hist"] = 2 * (dif - dea)

    changes = close.diff().iloc[1:]
    gains = _seeded_ewm(changes.clip(lower=0), config.rsi_window, 1 / config.rsi_window)
    losses = _seeded_ewm(-changes.clip(upper=0), config.rsi_window, 1 / config.rsi_window)
    total = gains + losses
    rsi = 100 * (gains / total).mask(total.eq(0), 0.5)
    values[f"rsi_{config.rsi_window}"] = rsi.reindex(close.index)

    mid = close.rolling(config.boll_window).mean()
    band = config.boll_std * close.rolling(config.boll_window).std(ddof=0)
    values["boll_mid"] = mid
    values["boll_upper"] = mid + band
    values["boll_lower"] = mid - band
    values[f"bias_{config.bias_window}"] = 100 * (close / close.rolling(config.bias_window).mean() - 1)
    values[f"roc_{config.roc_window}"] = 100 * (close / close.shift(config.roc_window) - 1)

    trend = pd.concat([averages[window] for window in config.trend_windows], axis=1)
    slopes = np.diff(trend.to_numpy(), axis=1)
    ready = trend.notna().all(axis=1)
    values["trend_up"] = _flag(pd.Series((slopes < 0).all(axis=1), index=close.index), ready)
    values["trend_down"] = _flag(pd.Series((slopes > 0).all(axis=1), index=close.index), ready)

    values["drawdown"] = close / close.rolling(config.drawdown_window).max() - 1
    prior_high = close.shift(1).rolling(config.breakout_window).max()
    values["prior_high"] = prior_high
    values["breakout"] = _flag(close.gt(prior_high), prior_high.notna())

    fast, slow = config.cross_windows
    spread = averages[fast] - averages[slow]
    previous = spread.shift(1)
    ready = spread.notna() & previous.notna()
    values["cross_up"] = _flag(spread.gt(0) & previous.le(0), ready)
    values["cross_down"] = _flag(spread.lt(0) & previous.ge(0), ready)
    return pd.DataFrame(values, index=close.index)


def compute_indicators(
    prices: pd.DataFrame,
    *,
    as_of,
    timeframe: str = "D",
    config: IndicatorConfig | Mapping | None = None,
    trading_dates: Iterable | None = None,
) -> pd.DataFrame:
    """Return input columns plus indicators, sorted by stock and session date.

    Dates are timezone-naive session dates. The as_of session is inclusive
    and is assumed to be at close. D retains each input row through as_of.
    W (Friday-ending week) and M (calendar month) keep completed periods
    with any observations, on their scheduled final trading day. Close and
    other input fields come from that day's row, if present. A bar is valid
    only if every scheduled session in the period has a valid close.

    Supply a complete exchange session calendar in trading_dates, optionally
    with dates after as_of for early holiday close alignment. The fallback is
    prices.attrs["calendar"], then weekdays. A calendar ending before the
    ordinary period close needs a session in a later period to certify an
    early close. Future prices never participate.

    Missing sessions or periods, invalid rows, and nonfinite or nonpositive
    closes reset all warm-up. MA, EMA, BOLL, BIAS and drawdown require their
    full windows; ROC, prior_high and RSI require window + 1 closes. MACD
    uses SMA-seeded EMA and hist = 2 * (DIF - DEA). DIF starts at the slow
    EMA warm-up; DEA and hist also require the signal window of DIF. BOLL
    uses population standard deviation. BIAS, ROC and RSI are percentages;
    drawdown is a nonpositive fraction of the current rolling peak. RSI is
    50 for a flat baseline. Prior highs are closing prices excluding today,
    and breakout is strict. Trends compare fast through slow MAs strictly.
    Crosses also require the previous bar. Unavailable flags are pd.NA.

    The output exposes MA/EMA windows used by trends, crosses, and MACD
    alongside the explicitly configured MA/EMA windows. Signals refer to the
    bar close. Evaluation can start at the next trading session's close.
    """
    if timeframe not in ("D", "W", "M"):
        raise ValueError("timeframe must be D, W or M")
    if config is None or isinstance(config, Mapping):
        config = IndicatorConfig(**({} if config is None else config))
    elif not isinstance(config, IndicatorConfig):
        raise TypeError("config must be an IndicatorConfig or mapping")
    missing = set(_PRICE_COLUMNS).difference(prices.columns)
    if not prices.columns.is_unique or missing:
        raise ValueError(f"prices requires unique columns and all of {_PRICE_COLUMNS}")
    as_of = pd.Timestamp(as_of)
    if pd.isna(as_of) or as_of.tz is not None:
        raise ValueError("as_of must be a timezone-naive date or timestamp")
    as_of = as_of.normalize()
    dates = _session_dates(prices["date"], "date")
    frame = prices.loc[dates <= as_of].copy()
    frame["date"] = dates[dates <= as_of]
    if not frame["stock_code"].map(lambda value: isinstance(value, str) and bool(value)).all():
        raise ValueError("stock_code must contain nonempty strings")
    frame["stock_code"] = pd.Series(
        frame["stock_code"].tolist(), index=frame.index, dtype=pd.Series([""]).dtype
    )
    if frame.duplicated(["stock_code", "date"]).any():
        raise ValueError("prices must be unique by stock_code and date through as_of")
    flags = frame["valid"].dropna()
    if not flags.map(lambda value: isinstance(value, (bool, np.bool_))).all():
        raise ValueError("valid must contain booleans")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce").astype(float)
    frame["valid"] = frame["valid"].eq(True).fillna(False)
    frame["valid"] &= np.isfinite(frame["close"]) & frame["close"].gt(0)
    frame = frame.sort_values(["stock_code", "date"]).reset_index(drop=True)

    ma_windows = tuple(dict.fromkeys((*config.ma_windows, *config.trend_windows, *config.cross_windows)))
    ema_windows = tuple(dict.fromkeys((*config.ema_windows, config.macd_fast, config.macd_slow)))
    empty = _segment_indicators(pd.Series(dtype=float), config, ma_windows, ema_windows)
    overlap = frame.columns.intersection(empty.columns)
    if len(overlap):
        raise ValueError(f"price columns conflict with indicators: {', '.join(overlap)}")
    if frame.empty:
        return pd.concat([frame, empty], axis=1).__finalize__(prices)

    if trading_dates is None:
        trading_dates = prices.attrs.get("calendar")
    calendar = _calendar_for(frame, as_of, timeframe, trading_dates)
    if timeframe == "D":
        positions = calendar.get_indexer(frame["date"])
    else:
        frame, positions = _period_bars(frame, calendar, as_of, timeframe)

    eligible = frame["valid"].to_numpy(dtype=bool)
    valid_rows = np.flatnonzero(eligible)
    stocks = frame["stock_code"].to_numpy()[valid_rows]
    breaks = (
        (np.diff(valid_rows) != 1)
        | (np.diff(positions[valid_rows]) != 1)
        | (stocks[1:] != stocks[:-1])
    )
    segments = np.split(valid_rows, np.flatnonzero(breaks) + 1)
    features = [
        _segment_indicators(frame["close"].iloc[rows], config, ma_windows, ema_windows)
        for rows in segments if rows.size
    ]
    calculated = pd.concat(features) if features else empty
    return pd.concat([frame, calculated.reindex(frame.index)], axis=1).__finalize__(prices)
