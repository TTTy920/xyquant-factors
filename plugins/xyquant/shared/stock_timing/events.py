"""Close-confirmed timing events with exact-session forward evaluation."""
from __future__ import annotations

from collections import Counter, defaultdict
from importlib.util import module_from_spec, spec_from_file_location
from numbers import Integral
from pathlib import Path

import numpy as np
import pandas as pd


# The legacy skill is shipped beside shared/ and exposes its engine through a
# script directory. Load it without adding that directory to global sys.path.
_engine_path = Path(__file__).resolve().parents[2] / "skills/conditional-return/scripts/cr_engine.py"
_engine_spec = spec_from_file_location("_xyquant_timing_cr_engine", _engine_path)
_engine = module_from_spec(_engine_spec)
_engine_spec.loader.exec_module(_engine)

_KEY = ["date", "stock_code"]
_STATUSES = (
    "valid", "immature_entry", "immature_exit",
    "missing_entry_price", "missing_exit_price", "missing_path_price",
)


def _dates(values, label):
    dates = pd.DatetimeIndex(pd.to_datetime(values, errors="raise"))
    if dates.tz is not None or dates.hasnans or not dates.equals(dates.normalize()):
        raise ValueError(f"{label} must contain timezone-naive session dates")
    return dates


def _date(value, label):
    return _dates([value], label)[0]


def _clip(frame, columns, cutoff, label):
    if not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique or not set(columns) <= set(frame.columns):
        raise ValueError(f"{label} requires unique columns including {', '.join(columns)}")
    dates = _dates(frame["date"], f"{label}.date")
    mask = dates <= cutoff
    clipped = frame.loc[mask, columns].copy()
    clipped["date"] = dates[mask]
    if "stock_code" in columns and not clipped["stock_code"].map(
        lambda code: isinstance(code, str) and bool(code.strip())
    ).all():
        raise ValueError(f"{label}.stock_code must be a nonempty string")
    return clipped


def _flag(series, label, *, nullable=False):
    known = series.dropna()
    if (not nullable and len(known) != len(series)) or (
        not pd.api.types.is_bool_dtype(known) and not known.map(
            lambda value: isinstance(value, (bool, np.bool_))
        ).all()
    ):
        raise ValueError(f"{label} must be boolean")
    return series.astype("boolean")


def _signal_frame(signals, cutoff):
    columns = _KEY + ["valid"]
    trigger = "signal" if "signal" in signals.columns else "selected"
    if trigger in signals.columns:
        columns.append(trigger)
    frame = _clip(signals, columns, cutoff, "signals")
    known = _flag(frame["valid"], "signals.valid")
    choice = _flag(frame[trigger], f"signals.{trigger}", nullable=True) if trigger in frame else known
    frame = frame[_KEY].assign(
        known=(known & choice.notna()).astype(bool),
        chosen=(known & choice.fillna(False)).astype(bool),
    )
    distinct = frame.drop_duplicates()
    if distinct.duplicated(_KEY).any():
        raise ValueError("conflicting duplicate signal keys")
    return distinct, len(frame) - len(distinct)


def _price_frame(frame, keys, cutoff, label):
    frame = _clip(frame, keys + ["close", "valid"], cutoff, label)
    if frame.duplicated(keys).any():
        raise ValueError(f"duplicate {label} keys")
    valid = _flag(frame["valid"], f"{label}.valid").to_numpy(dtype=bool)
    close = pd.to_numeric(frame["close"], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    frame["close"] = np.where(valid & np.isfinite(close) & (close > 0), close, np.nan)
    return frame


def _axis(calendar, prices, signals, cutoff):
    if calendar is None:
        return pd.DatetimeIndex(prices["date"]).union(pd.DatetimeIndex(signals["date"])).unique().sort_values()
    if isinstance(calendar, pd.DataFrame):
        if "date" not in calendar.columns:
            raise ValueError("calendar requires a date column")
        calendar = calendar["date"]
    dates = _dates(calendar, "calendar")
    dates = dates[dates <= cutoff].sort_values()
    if dates.has_duplicates:
        raise ValueError("calendar contains duplicate sessions")
    if not signals.loc[signals["known"], "date"].isin(dates).all():
        raise ValueError("known signals contain dates outside calendar")
    return dates


def _options(attrs, horizons):
    horizons = tuple(horizons)
    if not horizons or any(isinstance(h, bool) or not isinstance(h, Integral) or h < 1 for h in horizons):
        raise ValueError("horizons must contain positive session counts")
    horizons = sorted(set(map(int, horizons)))
    trigger = attrs.get("trigger", "every")
    cooldown = attrs.get("cooldown", 0)
    overlap = attrs.get("overlap", "allow")
    if trigger not in ("every", "first", "edge") or overlap not in ("allow", "drop"):
        raise ValueError("invalid trigger or overlap policy")
    if isinstance(cooldown, bool) or not isinstance(cooldown, Integral) or cooldown < 0:
        raise ValueError("cooldown must be a nonnegative integer")
    oos = attrs.get("oos_start")
    return horizons, trigger, int(cooldown), overlap, None if oos is None else _date(oos, "oos_start")


def _session_signals(frame, dates):
    daily = frame.set_index("date")[["chosen", "known"]].reindex(dates, fill_value=False)
    return daily[["chosen"]], daily[["known"]]


def _window_metrics(close, start, end):
    window = close[start:end + 1]
    if not np.isfinite(window).all():
        return None, None
    with np.errstate(over="ignore", invalid="ignore"):
        relatives = window / window[0] - 1
    if not np.isfinite(relatives).all():
        return None, None
    return float(relatives[-1]), float(relatives.min())


def _events_for_stock(code, keys, dates, close, benchmark, horizons, oos):
    if not keys:
        return []
    inactive_pool = np.zeros((len(dates), 1), dtype=bool)
    with np.errstate(over="ignore", invalid="ignore"):
        records, _ = _engine.event_returns(
            keys, dates, [code], close[:, None], inactive_pool, inactive_pool, inactive_pool,
            None, horizons, 1, len(dates) - 1, oos, include_paths=False,
        )
    for row in records:
        for field in (
            "unconditional_pool_n", "unconditional_valid_n", "unconditional_mean",
            "matched_pool_n", "matched_valid_n", "matched_mean", "industry_available",
            "unconditional_excess", "matched_excess",
        ):
            del row[field]
        row.update(max_adverse_change=None, benchmark_status=None, benchmark_return=None, excess_return=None)
        if row["status"] != "valid":
            continue
        entry = row["session"] + 1
        exit_ = entry + row["horizon"]
        _, adverse = _window_metrics(close, entry, exit_)
        if adverse is None:
            row.update(status="missing_path_price", return_value=None)
            continue
        row["max_adverse_change"] = adverse
        if benchmark is not None:
            baseline, _ = _window_metrics(benchmark, entry, exit_)
            row["benchmark_status"] = "valid" if baseline is not None else "missing_benchmark_price"
            if baseline is not None:
                row.update(benchmark_return=baseline, excess_return=row["return_value"] - baseline)
    return records


def _coverage(values):
    return {"start": min(values), "end": max(values)} if values else {"start": None, "end": None}


def _stats(rows, horizon, group):
    counts = Counter(row["status"] for row in rows)
    valid = [row for row in rows if row["status"] == "valid"]
    returns = np.array([row["return_value"] for row in valid])
    sessions = np.array([row["session"] for row in valid], dtype=int)
    up = returns > 0
    block = max(10, horizon + 2)
    mean_low, mean_high, blocks = _engine._blocks_ci(sessions, returns, block, 0, 9421)
    win_low, win_high, _ = _engine._blocks_ci(sessions, up.astype(float), block, 0, 9421)
    paired = [row for row in valid if row["benchmark_status"] == "valid"]
    return {
        "horizon": horizon,
        "group": group,
        "events": len(rows),
        "valid": len(valid),
        "valid_stocks": len({row["stock_code"] for row in valid}),
        "status_counts": {status: counts[status] for status in _STATUSES},
        "mean": float(returns.mean()) if valid else None,
        "median": float(np.median(returns)) if valid else None,
        "win_rate": float(up.mean()) if valid else None,
        "mean_max_adverse_change": float(np.mean([row["max_adverse_change"] for row in valid])) if valid else None,
        "benchmark_valid": len(paired),
        "mean_benchmark_return": float(np.mean([row["benchmark_return"] for row in paired])) if paired else None,
        "mean_excess_return": float(np.mean([row["excess_return"] for row in paired])) if paired else None,
        "valid_signal_interval": _coverage([row["date"] for row in valid]),
        "valid_price_interval": {
            "start": min((row["entry_date"] for row in valid), default=None),
            "end": max((row["exit_date"] for row in valid), default=None),
        },
        "mean_ci_low": mean_low,
        "mean_ci_high": mean_high,
        "win_rate_ci_low": win_low,
        "win_rate_ci_high": win_high,
        "effective_date_blocks": blocks,
        "date_block_sessions": block,
    }


def evaluate_events(signals, prices, *, as_of, horizons=(5, 10, 20, 60), calendar=None):
    """Return JSON-ready events, summary, event_counts and metadata.

    Signals use date/stock_code/valid with optional boolean signal (or selected).
    Without a trigger column, each valid row is an event candidate. Identical
    signal keys are collapsed; conflicting keys are rejected. Set signals.attrs
    trigger (every/edge/first), cooldown (sessions), overlap (allow/drop) or
    oos_start to use the legacy selection and chronological split policies.

    Prices use date/stock_code/close/valid. An optional prices.attrs["benchmark"]
    frame uses date/close/valid and is evaluated on the same holding windows.
    Calendar comes from the argument, prices.attrs["calendar"], or observed
    price/signal dates. Only a supplied market calendar can identify sessions
    missing from the entire input. Entry uses the next session close; a horizon
    of h exits h sessions after entry. Every close from entry through exit
    must be usable. Max adverse change is the minimum cumulative return from
    entry along that window, including the zero return at entry.
    """
    if not isinstance(signals, pd.DataFrame) or not isinstance(prices, pd.DataFrame):
        raise ValueError("signals and prices must be pandas DataFrames")
    cutoff = _date(as_of, "as_of")
    horizons, trigger, cooldown, overlap, oos = _options(signals.attrs, horizons)
    signal_frame, duplicates = _signal_frame(signals, cutoff)
    price_frame = _price_frame(prices, _KEY, cutoff, "prices")
    axis_source = "explicit"
    if calendar is None:
        calendar = prices.attrs.get("calendar")
        axis_source = "prices.attrs" if calendar is not None else "observed"
    dates = _axis(calendar, price_frame, signal_frame, cutoff)

    benchmark = prices.attrs.get("benchmark")
    if benchmark is not None:
        baseline = _price_frame(benchmark, ["date"], cutoff, "benchmark")
        benchmark = baseline.set_index("date")["close"].reindex(dates).to_numpy()

    records = []
    counts = Counter({
        "raw_triggers": 0, "suppressed_continuous": 0, "suppressed_stock_repeat": 0,
        "suppressed_cooldown": 0, "suppressed_overlap": 0, "accepted_events": 0,
        "duplicate_rows": duplicates,
    })
    active = signal_frame.loc[signal_frame["chosen"], "stock_code"].unique()
    prices_by_stock = price_frame.loc[price_frame["stock_code"].isin(active)].groupby("stock_code")
    price_symbols = prices_by_stock.groups
    for code, frame in signal_frame.loc[signal_frame["stock_code"].isin(active)].groupby("stock_code"):
        chosen, known = _session_signals(frame, dates)
        # Unknown signals cannot reset an edge. Only known observations can
        # change the legacy latch, and positions still count full sessions.
        observed = np.flatnonzero(known.to_numpy()[:, 0]).tolist()
        keys, audit = _engine.event_indices(
            chosen, known, observed, min(max(horizons), len(dates)), trigger, min(cooldown, len(dates)), overlap,
        )
        counts.update(audit)
        counts["accepted_events"] += len(keys)
        close = np.full(len(dates), np.nan)
        if code in price_symbols:
            close = prices_by_stock.get_group(code).set_index("date")["close"].reindex(dates).to_numpy()
        records.extend(_events_for_stock(code, keys, dates, close, benchmark, horizons, oos))
    records.sort(key=lambda row: (row["date"], row["stock_code"], row["horizon"]))

    groups = defaultdict(list)
    for row in records:
        groups[row["horizon"], "all"].append(row)
        if oos is not None:
            groups[row["horizon"], row["split"]].append(row)
    names = ("all",) if oos is None else ("all", "in_sample", "oos", "purged")
    return {
        "events": records,
        "summary": [_stats(groups[h, name], h, name) for h in horizons for name in names],
        "event_counts": dict(counts),
        "metadata": {
            "as_of": cutoff.date().isoformat(),
            "calendar_source": axis_source,
            "calendar_interval": _coverage(list(dates.strftime("%Y-%m-%d"))),
            "calendar_sessions": len(dates),
            "horizons": horizons,
            "entry_lag": 1,
            "trigger": trigger,
            "cooldown": cooldown,
            "overlap": overlap,
            "benchmark": benchmark is not None,
            "oos_start": None if oos is None else oos.date().isoformat(),
        },
    }
