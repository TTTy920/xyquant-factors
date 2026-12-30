"""Calendar-aligned forward close returns and path availability for explore."""

import numpy as np
import pandas as pd


_KEY = ["date", "stock_code"]


def _dates_at(calendar, positions):
    dates = np.full(len(positions), np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
    known = (positions >= 0) & (positions < len(calendar))
    dates[known] = calendar.to_numpy(dtype="datetime64[ns]")[positions[known]]
    return dates


def _forward(config, calendar, prices, sample):
    entry_lag = config["entry_lag"]
    holding = config["holding_period"]
    as_of = pd.Timestamp(config["as_of"])
    sample = sample[_KEY].reset_index(drop=True).copy()
    signal_positions = calendar.get_indexer(pd.DatetimeIndex(sample["date"]))
    if (signal_positions < 0).any():
        raise ValueError("Explore return signal date is absent from the trading calendar.")
    entry_positions = signal_positions + min(entry_lag, len(calendar))
    entry_dates = _dates_at(calendar, entry_positions)
    exit_dates = _dates_at(calendar, entry_positions + min(holding, len(calendar)))
    cutoff = as_of.to_datetime64()
    mature = ~np.isnat(exit_dates) & (exit_dates <= cutoff)

    # Index only dated observations available by the research cutoff. Audit
    # duplicate keys and exclude conflicting measurements from lookup.
    observed_count = calendar.searchsorted(as_of, side="right")
    needed_dates = calendar[:observed_count]
    max_observed_offset = -1
    if len(sample):
        start = int(entry_positions.min())
        stop = min(observed_count, int(entry_positions.max()) + holding + 1)
        needed_dates = needed_dates[start:stop]
        max_observed_offset = min(holding, observed_count - 1 - start)
    else:
        needed_dates = needed_dates[:0]
    market = prices.loc[prices["date"].isin(needed_dates), _KEY + ["adj_close", "listed"]]
    market = market.set_index(_KEY)
    close = pd.to_numeric(market["adj_close"], errors="coerce").astype(float)
    market["adj_close"] = close.where(np.isfinite(close) & close.gt(0))
    # B normalizes listing to float64. Also accept Boolean and integer
    # inputs, while retaining missing or invalid states as unknown.
    flags = pd.to_numeric(market["listed"], errors="coerce").astype(float)
    market["listed"] = flags.where(flags.isin([0, 1]))
    duplicate = market.index.duplicated(keep=False)
    duplicate_keys = market.index[duplicate].unique()
    if len(duplicate_keys):
        conflicts = market.loc[duplicate].groupby(level=_KEY).nunique(dropna=False).gt(1)
        market = market.loc[~market.index.duplicated()].copy()
        for column in ("adj_close", "listed"):
            market.loc[conflicts.index[conflicts[column]], column] = np.nan
    close = market["adj_close"].to_numpy()
    listed = market["listed"].to_numpy()

    codes = sample["stock_code"]
    worst_close = np.full(len(sample), np.inf)
    missing_days = np.zeros(len(sample), dtype=np.int64)
    unknown_listing_days = np.zeros(len(sample), dtype=np.int64)
    unknown_listing_price_days = np.zeros(len(sample), dtype=np.int64)
    duplicate_days = np.zeros(len(sample), dtype=np.int64)
    first_delisted_date = np.full(len(sample), np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
    first_missing_price_date = first_delisted_date.copy()
    first_unknown_listing_date = first_delisted_date.copy()
    entry_close = np.full(len(sample), np.nan)
    exit_close = entry_close.copy()

    # Vectorized on the entire sample per holding-day offset. Only a single
    # offset's scratch arrays are held in memory, regardless of the horizon.
    for offset in range(max_observed_offset + 1):
        dates = _dates_at(calendar, entry_positions + offset)
        observable = ~np.isnat(dates) & (dates <= cutoff)
        keys = pd.MultiIndex.from_arrays([dates[observable], codes[observable]], names=_KEY)
        lookup = market.index.get_indexer(keys)
        matched = lookup >= 0
        day_close = np.full(len(sample), np.nan)
        day_listed = day_close.copy()
        indices = np.flatnonzero(observable)[matched]
        day_close[indices] = close[lookup[matched]]
        day_listed[indices] = listed[lookup[matched]]
        missing_price = observable & np.isnan(day_close)
        first_missing = missing_price & np.isnat(first_missing_price_date)
        first_missing_price_date[first_missing] = dates[first_missing]
        missing_days += missing_price
        unknown_listing = observable & np.isnan(day_listed)
        first_unknown = unknown_listing & np.isnat(first_unknown_listing_date)
        first_unknown_listing_date[first_unknown] = dates[first_unknown]
        unknown_listing_days += unknown_listing
        unknown_listing_price_days += unknown_listing & ~missing_price
        if len(duplicate_keys):
            duplicate_days[observable] += keys.isin(duplicate_keys)
        delisted_today = (day_listed == 0) & np.isnat(first_delisted_date)
        first_delisted_date[delisted_today] = dates[delisted_today]
        worst_close = np.fmin(worst_close, np.where(day_listed == 1, day_close, np.nan))
        if offset == 0:
            entry_close = day_close
        if offset == holding:
            exit_close = day_close

    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        forward = exit_close / entry_close - 1
        adverse = worst_close / entry_close - 1
    status = np.select(
        [
            ~mature,
            ~np.isnat(first_delisted_date),
            np.isnan(entry_close),
            np.isnan(exit_close),
            unknown_listing_price_days > 0,
            missing_days > 0,
            ~np.isfinite(forward),
        ],
        [
            "unmatured", "delisted", "missing_entry_price", "missing_exit_price",
            "unknown_listing", "missing_path_price", "invalid_return",
        ],
        default="ok",
    )
    valid = status == "ok"
    sample["entry_date"] = entry_dates
    sample["exit_date"] = exit_dates
    sample["entry_close"] = entry_close
    sample["exit_close"] = exit_close
    sample["forward_return"] = np.where(valid, forward, np.nan)
    sample["max_adverse_excursion"] = np.where(valid, adverse, np.nan)
    sample["return_status"] = status
    sample["path_status"] = status
    sample["first_delisted_date"] = first_delisted_date
    sample["first_missing_price_date"] = first_missing_price_date
    sample["first_unknown_listing_date"] = first_unknown_listing_date
    sample["missing_price_days"] = missing_days
    sample["unknown_listing_days"] = unknown_listing_days
    sample["unknown_listing_price_days"] = unknown_listing_price_days
    sample["duplicate_price_days"] = duplicate_days
    return sample


def compute_returns(config, state):
    """Return a reusable forward label for every A member, including failures."""
    calendar = pd.DatetimeIndex(state["calendar"]["date"]).sort_values()
    if calendar.has_duplicates or calendar.hasnans:
        raise ValueError("Explore returns require a unique, non-missing trading calendar.")
    result = _forward(config, calendar, state["prices"], state["base_members"])
    return {"forward_returns": result}
