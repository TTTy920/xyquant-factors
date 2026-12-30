"""Trading calendar alignment, decoupled observation/rebalance schedules, and forward returns."""
from __future__ import annotations

from datetime import date
from typing import Sequence

import numpy as np
import pandas as pd

from .contracts import (
    DataContractError,
    EXECUTION_MODES,
    OBSERVATION_FREQS,
    REBALANCE_FREQS,
    iso_date,
)

_PERIOD_FREQ_MAP = {
    "daily": None,
    "weekly": "W-SUN",
    "monthly": "M",
    "quarterly": "Q-DEC",
}
_BIWEEKLY_ANCHOR = date(1970, 1, 5)


def validate_calendar(calendar: Sequence[str]) -> list[str]:
    """Validate trading calendar as a unique, sorted list of ISO YYYY-MM-DD dates."""
    if not calendar:
        raise DataContractError("calendar must be non-empty")
    dates = [iso_date(d) for d in calendar]
    if len(set(dates)) != len(dates):
        raise DataContractError("duplicate calendar dates")
    return sorted(dates)


def legacy_period_pairs(
    calendar: Sequence[str],
    start: str,
    end: str,
    frequency: str,
    calendar_through: str,
) -> list[tuple[str, str | None]]:
    """Exact match to legacy rankic_engine.period_pairs (closed natural periods)."""
    start_s, end_s, through_s = iso_date(start), iso_date(end), iso_date(calendar_through)
    if start_s > end_s or through_s < end_s or frequency not in _PERIOD_FREQ_MAP:
        raise DataContractError("calendar coverage or frequency is invalid")
    dates = validate_calendar(calendar)
    dates = [d for d in dates if d <= through_s]
    if not dates or dates[0] > end_s:
        return []
    if frequency == "daily":
        return [
            (day, dates[i + 1] if i + 1 < len(dates) else None)
            for i, day in enumerate(dates)
            if start_s <= day <= end_s
        ]
    groups: dict[pd.Period, str] = {}
    for day in dates:
        period = pd.Period(day, freq=_PERIOD_FREQ_MAP[frequency])
        if period.end_time.date().isoformat() <= through_s:
            groups[period] = day
    return [
        (day, groups.get(period + 1))
        for period, day in sorted(groups.items())
        if start_s <= day <= end_s
    ]


def select_observation_dates(
    calendar: Sequence[str],
    start: str,
    end: str,
    obs_freq: str = "daily",
    *,
    calendar_through: str | None = None,
    closed_natural_periods: bool = True,
) -> list[str]:
    """Select observation dates on the trading calendar decoupled from holding period."""
    if obs_freq not in OBSERVATION_FREQS:
        raise DataContractError(f"invalid obs_freq: {obs_freq}")
    dates = validate_calendar(calendar)
    start_s, end_s = iso_date(start), iso_date(end)
    if start_s > end_s:
        raise DataContractError("start must be <= end")
    through_s = iso_date(calendar_through) if calendar_through is not None else dates[-1]
    dates = [d for d in dates if d <= through_s]
    if not dates or dates[0] > end_s:
        return []

    if obs_freq == "daily":
        return [d for d in dates if start_s <= d <= end_s]

    groups: dict[pd.Period, str] = {}
    freq_code = _PERIOD_FREQ_MAP[obs_freq]
    for day in dates:
        period = pd.Period(day, freq=freq_code)
        if not closed_natural_periods or period.end_time.date().isoformat() <= through_s:
            groups[period] = day
    return [day for _, day in sorted(groups.items()) if start_s <= day <= end_s]


def _rebalance_bucket(day_str: str, freq: str) -> tuple[int, ...]:
    d = date.fromisoformat(day_str)
    if freq == "weekly":
        iso = d.isocalendar()
        return (iso[0], iso[1])
    if freq == "biweekly":
        return ((d - _BIWEEKLY_ANCHOR).days // 14,)
    if freq == "monthly":
        return (d.year, d.month)
    if freq == "quarterly":
        return (d.year, (d.month - 1) // 3)
    raise DataContractError(f"unsupported bucket frequency: {freq}")


def select_rebalance_dates(
    calendar: Sequence[str],
    start: str,
    end: str,
    rebalance_freq: str = "monthly",
    *,
    every_n: int | None = None,
    calendar_through: str | None = None,
) -> list[str]:
    """Select portfolio rebalance signal dates independently of observation freq & horizons."""
    if rebalance_freq not in REBALANCE_FREQS:
        raise DataContractError(f"invalid rebalance_freq: {rebalance_freq}")
    if rebalance_freq == "every_n" and (type(every_n) is not int or every_n < 1):
        raise DataContractError("every_n must be an integer >= 1 when rebalance_freq='every_n'")

    dates = validate_calendar(calendar)
    start_s, end_s = iso_date(start), iso_date(end)
    if start_s > end_s:
        raise DataContractError("start must be <= end")
    through_s = iso_date(calendar_through) if calendar_through is not None else dates[-1]
    dates = [d for d in dates if d <= through_s]
    in_range = [d for d in dates if start_s <= d <= end_s]
    if not in_range:
        return []

    if rebalance_freq == "daily":
        return in_range
    if rebalance_freq == "every_n":
        assert every_n is not None
        return [d for idx, d in enumerate(in_range) if idx % every_n == 0]

    # Period-end trading days (last trading day in each bucket within available calendar)
    selected: list[str] = []
    idx_map = {d: i for i, d in enumerate(dates)}
    for day in in_range:
        i = idx_map[day]
        cur_bucket = _rebalance_bucket(day, rebalance_freq)
        if i + 1 < len(dates):
            next_bucket = _rebalance_bucket(dates[i + 1], rebalance_freq)
            if cur_bucket != next_bucket:
                selected.append(day)
        else:
            # Last date in calendar: include only if natural period is closed by through_s
            if rebalance_freq in _PERIOD_FREQ_MAP and _PERIOD_FREQ_MAP[rebalance_freq] is not None:
                period = pd.Period(day, freq=_PERIOD_FREQ_MAP[rebalance_freq])
                if period.end_time.date().isoformat() <= through_s:
                    selected.append(day)
            else:
                selected.append(day)
    return selected


def build_horizon_schedule(
    calendar: Sequence[str],
    obs_dates: Sequence[str],
    horizon: int,
    *,
    price_through: str | None = None,
    execution_mode: str = "close_to_close",
) -> pd.DataFrame:
    """Map each observation signal_date to (entry_date, return_end_date, is_mature).

    - close_to_close: entry = signal_date close, return_end = calendar[idx + horizon] close.
    - next_close_to_close: entry = calendar[idx + 1] close, return_end = calendar[idx + 1 + horizon] close.
    Immature tail periods where return_end_date is unavailable or > price_through are
    explicitly flagged with is_mature=False, status='incomplete', reason='exit_not_available'.
    """
    if type(horizon) is not int or horizon < 1:
        raise DataContractError("horizon must be a positive integer")
    if execution_mode not in EXECUTION_MODES:
        raise DataContractError(f"invalid execution_mode: {execution_mode}")

    dates = validate_calendar(calendar)
    idx_map = {d: i for i, d in enumerate(dates)}
    price_cap = iso_date(price_through) if price_through is not None else dates[-1]
    entry_offset = 0 if execution_mode == "close_to_close" else 1

    rows: list[dict[str, object]] = []
    for raw_d in obs_dates:
        sig = iso_date(raw_d)
        if sig not in idx_map:
            raise DataContractError(f"observation date {sig} is not in trading calendar")
        i = idx_map[sig]
        entry_idx = i + entry_offset
        exit_idx = entry_idx + horizon

        if entry_idx >= len(dates):
            rows.append(
                {
                    "signal_date": sig,
                    "entry_date": None,
                    "return_end_date": None,
                    "horizon": horizon,
                    "is_mature": False,
                    "status": "incomplete",
                    "reason": "entry_not_available",
                }
            )
            continue

        entry_d = dates[entry_idx]
        if entry_d > price_cap:
            rows.append(
                {
                    "signal_date": sig,
                    "entry_date": entry_d,
                    "return_end_date": None,
                    "horizon": horizon,
                    "is_mature": False,
                    "status": "incomplete",
                    "reason": "entry_not_available",
                }
            )
            continue

        if exit_idx >= len(dates):
            rows.append(
                {
                    "signal_date": sig,
                    "entry_date": entry_d,
                    "return_end_date": None,
                    "horizon": horizon,
                    "is_mature": False,
                    "status": "incomplete",
                    "reason": "exit_not_available",
                }
            )
            continue

        exit_d = dates[exit_idx]
        if exit_d > price_cap:
            rows.append(
                {
                    "signal_date": sig,
                    "entry_date": entry_d,
                    "return_end_date": exit_d,
                    "horizon": horizon,
                    "is_mature": False,
                    "status": "incomplete",
                    "reason": "exit_not_available",
                }
            )
            continue

        rows.append(
            {
                "signal_date": sig,
                "entry_date": entry_d,
                "return_end_date": exit_d,
                "horizon": horizon,
                "is_mature": True,
                "status": "ready",
                "reason": "",
            }
        )

    columns = [
        "signal_date",
        "entry_date",
        "return_end_date",
        "horizon",
        "is_mature",
        "status",
        "reason",
    ]
    return pd.DataFrame(rows, columns=columns)


def compute_forward_returns(
    price_wide: pd.DataFrame,
    schedule: pd.DataFrame,
) -> pd.DataFrame:
    """Compute forward returns aligned to schedule.signal_date with strict validity checks.

    Non-positive or non-finite entry/exit prices yield NaN (no forward-fill).
    Immature periods yield an all-NaN row.
    """
    codes = list(price_wide.columns)
    if schedule.empty:
        return pd.DataFrame(index=pd.Index([], name="signal_date"), columns=codes, dtype=float)

    data = np.full((len(schedule), len(codes)), np.nan, dtype=float)
    price_index = set(price_wide.index)

    for row_idx, row in enumerate(schedule.itertuples(index=False)):
        if not row.is_mature:
            continue
        entry_d = row.entry_date
        exit_d = row.return_end_date
        if entry_d not in price_index or exit_d not in price_index:
            continue
        buy = price_wide.loc[entry_d].to_numpy(dtype=float, copy=False)
        sell = price_wide.loc[exit_d].to_numpy(dtype=float, copy=False)
        with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
            ret = sell / buy - 1.0
        valid = np.isfinite(buy) & (buy > 0.0) & np.isfinite(sell) & (sell > 0.0) & np.isfinite(ret)
        data[row_idx, valid] = ret[valid]

    return pd.DataFrame(data, index=pd.Index(schedule["signal_date"].tolist(), name="signal_date"), columns=codes)
