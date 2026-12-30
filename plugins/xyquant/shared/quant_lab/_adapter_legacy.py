"""Convert Quant Lab long tables into the existing RC10 screen and ledger interfaces."""

from contextlib import contextmanager
import importlib
from itertools import groupby
import sys

import pandas as pd

from .data import PLUGIN_ROOT, date_param, normalize_table, required_table


@contextmanager
def screen_imports():
    folder = str(PLUGIN_ROOT / "skills" / "factor-screening" / "scripts")
    sys.path.insert(0, folder)
    try:
        yield
    finally:
        sys.path.remove(folder)


def screen_modules(*names):
    with screen_imports():
        return tuple(importlib.import_module(name) for name in names)


def frame(inputs, name, cutoff, *, start=None):
    return normalize_table(required_table(inputs, name), name, cutoff, start=start)


def frame_date_strings(frame):
    return frame.assign(date=frame["date"].dt.strftime("%Y-%m-%d"))


def panels(factors, names):
    named = factors[factors["factor"].isin(names)]
    groups = named.groupby(["date", "factor"], sort=True)
    result = {}
    for (session, factor), rows in groups:
        result.setdefault(session.date(), {})[factor] = {
            item.stock_code: float(item.value) if pd.notna(item.value) else None
            for item in rows.itertuples(index=False)
        }
    return result


def by_day(frame, value):
    return {day.date(): rows.set_index("stock_code")[value].to_dict()
            for day, rows in frame.groupby("date", sort=True)}


def market_map(prices, execution):
    has_flags = {"buy", "sell"}.intersection(prices.columns)
    if has_flags and has_flags != {"buy", "sell"}:
        raise ValueError("prices requires both buy and sell when specifying tradeability")
    if not has_flags and execution != "close":
        raise ValueError("Open/VWAP execution requires explicit buy and sell flags")
    execution_columns = {"close": "adj_close", "open": "adj_open", "vwap": "adj_vwap"}
    if execution not in execution_columns or execution_columns[execution] not in prices:
        raise ValueError("Requested execution price column is missing or unsupported")
    explicit = bool(has_flags)
    warnings = [] if explicit and "delisted" in prices else [
        "Missing explicit execution or delisting states use the RC10 historical observation proxy."
    ]
    market = {}
    for day, rows in groupby(prices.itertuples(index=False), key=lambda row: row.date):
        marks = {}
        for row in rows:
            known_listed = pd.notna(row.listed) and bool(row.listed)
            default_delisted = pd.notna(row.listed) and not bool(row.listed)
            tradeable = known_listed and pd.notna(row.adj_close) and row.adj_close > 0
            mark = {price: _number(getattr(row, column, None)) for price, column in execution_columns.items()}
            market_flags = {}
            for flag in ("buy", "sell"):
                value = getattr(row, flag, tradeable)
                market_flags[flag] = bool(value) if pd.notna(value) and pd.notna(row.listed) else None
                reason = getattr(row, f"{flag}_reason", None)
                market_flags[f"{flag}_reason"] = str(reason) if pd.notna(reason) else None
            delisted = getattr(row, "delisted", default_delisted)
            marks[row.stock_code] = {
                **mark, **market_flags, "delisted": bool(delisted) if pd.notna(delisted) else False,
                "settlement": _number(getattr(row, "settlement", None)),
            }
        market[day.date()] = marks
    return market, warnings


def _number(value):
    return float(value) if pd.notna(value) else None


def backtest_calendar(inputs, end, next_session):
    source = required_table(inputs, "calendar")
    dates = normalize_table(source, "calendar", pd.Timestamp.max.normalize())["date"].tolist()
    first_after_end = next((day for day in dates if day > end), None)
    if next_session is not None:
        explicit = date_param(next_session)
        if explicit <= end or (first_after_end is not None and first_after_end != explicit):
            raise ValueError("next_session must agree with the first calendar session after backtest.end")
        first_after_end = explicit
    if first_after_end is None:
        raise ValueError("RC10 requires the first known calendar session after backtest.end")
    # The extra session certifies period boundaries. No market data is read for it.
    return [day.date() for day in dates if day <= end] + [first_after_end.date()]


def dated_records(rows):
    result = pd.DataFrame(rows)
    for col in ("date", "signal_date", "execution", "start", "end"):
        if col in result:
            result[col] = pd.to_datetime(result[col])
    return result
