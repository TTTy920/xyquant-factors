"""Unified logical input contracts, validation, and configuration dataclasses."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import math
import re
from typing import Any, Sequence

import numpy as np
import pandas as pd


class DataContractError(ValueError):
    """Raised when logical input tables or configuration violate the contract."""


OBSERVATION_FREQS = ("daily", "weekly", "monthly", "quarterly")
REBALANCE_FREQS = ("daily", "weekly", "biweekly", "monthly", "quarterly", "every_n")
EXECUTION_MODES = ("close_to_close", "next_close_to_close")
NEUTRALIZATION_MODES = (
    "raw",
    "industry",
    "market_cap",
    "industry_cap",
    "barra",
    "industry_barra",
)


def iso_date(value: Any) -> str:
    """Validate and normalize an ISO YYYY-MM-DD date string."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise DataContractError("date must be an ISO YYYY-MM-DD string")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise DataContractError(f"invalid calendar date: {value}") from exc


def normalize_code(value: Any) -> str:
    """Normalize A-share stock code to exchange-suffixed format (e.g. 000001.SZ)."""
    if not isinstance(value, str):
        raise DataContractError("stock codes must be strings preserving leading zeros")
    code = value.strip().upper()
    if re.fullmatch(r"(SH|SZ|BJ)\d{6}", code):
        code = code[2:] + "." + code[:2]
    if re.fullmatch(r"\d{6}", code):
        exchange = (
            "SH"
            if code.startswith(("6", "9"))
            else "BJ"
            if code.startswith(("4", "8"))
            else "SZ"
        )
        if code.startswith("92"):
            exchange = "BJ"
        code += "." + exchange
    if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code):
        raise DataContractError(f"invalid stock code: {value!r}")
    return code


def is_a_share(code: str) -> bool:
    """Check whether a normalized code belongs to A-share equity code ranges."""
    return (
        (code.endswith(".SH") and code.startswith("6"))
        or (code.endswith(".SZ") and code.startswith(("00", "30")))
        or (code.endswith(".BJ") and code.startswith(("43", "83", "87", "88", "92")))
    )


def _check_finite_nonneg(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DataContractError(f"{name} must be a finite non-negative number")
    if not math.isfinite(value) or value < 0:
        raise DataContractError(f"{name} must be finite and >= 0")


@dataclass(frozen=True)
class SnapshotMeta:
    """Point-in-time snapshot metadata carried into all research outputs."""

    as_of_date: str | None = None
    snapshot_version: str | None = None
    calendar_through: str | None = None
    price_through: str | None = None
    data_origin: str = "unspecified"
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for attr in ("as_of_date", "calendar_through", "price_through"):
            val = getattr(self, attr)
            if val is not None:
                object.__setattr__(self, attr, iso_date(val))
        if self.snapshot_version is not None and not isinstance(self.snapshot_version, str):
            raise DataContractError("snapshot_version must be a string or None")
        if not isinstance(self.data_origin, str) or not self.data_origin.strip():
            raise DataContractError("data_origin must be a non-empty string")
        object.__setattr__(self, "notes", tuple(str(n) for n in self.notes))


@dataclass(frozen=True)
class CostModel:
    """Proportional transaction cost model applied to realistic drifted turnover."""

    buy_fee: float = 0.0003
    sell_fee: float = 0.0003
    stamp_duty: float = 0.0005
    slippage_bps: float = 5.0
    short_borrow_annual: float = 0.0
    note: str = (
        "Close-to-close theoretical execution with proportional turnover cost; "
        "ignores limit-up/down, suspension, liquidity constraints, and market impact."
    )

    def __post_init__(self) -> None:
        _check_finite_nonneg("buy_fee", self.buy_fee)
        _check_finite_nonneg("sell_fee", self.sell_fee)
        _check_finite_nonneg("stamp_duty", self.stamp_duty)
        _check_finite_nonneg("slippage_bps", self.slippage_bps)
        _check_finite_nonneg("short_borrow_annual", self.short_borrow_annual)

    @property
    def buy_cost_rate(self) -> float:
        return float(self.buy_fee) + float(self.slippage_bps) / 10_000.0

    @property
    def sell_cost_rate(self) -> float:
        return float(self.sell_fee) + float(self.stamp_duty) + float(self.slippage_bps) / 10_000.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "buy_fee": float(self.buy_fee),
            "sell_fee": float(self.sell_fee),
            "stamp_duty": float(self.stamp_duty),
            "slippage_bps": float(self.slippage_bps),
            "short_borrow_annual": float(self.short_borrow_annual),
            "buy_cost_rate": self.buy_cost_rate,
            "sell_cost_rate": self.sell_cost_rate,
            "note": self.note,
        }


@dataclass(frozen=True)
class LabConfig:
    """Decoupled configuration for factor research runs."""

    start: str | None = None
    end: str | None = None
    obs_freq: str = "daily"
    horizons: tuple[int, ...] = (1, 5, 10, 20, 60)
    rebalance_freq: str = "monthly"
    rebalance_every_n: int | None = None
    closed_natural_periods: bool = True
    execution_mode: str = "close_to_close"
    neutralization_modes: tuple[str, ...] = ("raw",)
    barra_columns: tuple[str, ...] = ()
    quantiles: tuple[int, ...] = (5, 10)
    direction: int = 1
    min_stocks: int = 20
    rolling_window: int = 20
    recent_window: int = 20
    autocorr_lags: tuple[int, ...] = (1, 5, 20)
    hac_max_lag: int | None = None
    cost_model: CostModel = field(default_factory=CostModel)
    universes: tuple[str, ...] = ("all_a",)
    benchmark_name: str | None = None
    include_legacy_rankic: bool = False

    def __post_init__(self) -> None:
        if self.start is not None:
            object.__setattr__(self, "start", iso_date(self.start))
        if self.end is not None:
            object.__setattr__(self, "end", iso_date(self.end))
        if self.start is not None and self.end is not None and self.start > self.end:
            raise DataContractError("start must be <= end")
        if self.obs_freq not in OBSERVATION_FREQS:
            raise DataContractError(f"obs_freq must be one of {OBSERVATION_FREQS}")
        if self.rebalance_freq not in REBALANCE_FREQS:
            raise DataContractError(f"rebalance_freq must be one of {REBALANCE_FREQS}")
        if self.rebalance_freq == "every_n":
            if type(self.rebalance_every_n) is not int or self.rebalance_every_n < 1:
                raise DataContractError("rebalance_every_n must be an integer >= 1 when rebalance_freq='every_n'")
        if self.execution_mode not in EXECUTION_MODES:
            raise DataContractError(f"execution_mode must be one of {EXECUTION_MODES}")

        horizons = tuple(self.horizons)
        if not horizons or any(type(h) is not int or h < 1 for h in horizons):
            raise DataContractError("horizons must be a non-empty sequence of positive integers")
        # Preserve order, deduplicate
        object.__setattr__(self, "horizons", tuple(dict.fromkeys(horizons)))

        n_modes = tuple(self.neutralization_modes)
        if not n_modes or any(m not in NEUTRALIZATION_MODES for m in n_modes):
            raise DataContractError(f"neutralization_modes must be non-empty subset of {NEUTRALIZATION_MODES}")
        object.__setattr__(self, "neutralization_modes", tuple(dict.fromkeys(n_modes)))

        object.__setattr__(self, "barra_columns", tuple(dict.fromkeys(str(c) for c in self.barra_columns)))

        quantiles = tuple(self.quantiles)
        if any(type(q) is not int or q < 2 for q in quantiles):
            raise DataContractError("quantiles must be integers >= 2")
        object.__setattr__(self, "quantiles", tuple(dict.fromkeys(quantiles)))

        if self.direction not in (1, -1):
            raise DataContractError("direction must be 1 or -1")
        if type(self.min_stocks) is not int or self.min_stocks < 3:
            raise DataContractError("min_stocks must be an integer >= 3")
        if type(self.rolling_window) is not int or self.rolling_window < 2:
            raise DataContractError("rolling_window must be an integer >= 2")
        if type(self.recent_window) is not int or self.recent_window < 1:
            raise DataContractError("recent_window must be an integer >= 1")

        lags = tuple(self.autocorr_lags)
        if any(type(lag) is not int or lag < 1 for lag in lags):
            raise DataContractError("autocorr_lags must be positive integers")
        object.__setattr__(self, "autocorr_lags", tuple(dict.fromkeys(lags)))

        if self.hac_max_lag is not None and (type(self.hac_max_lag) is not int or self.hac_max_lag < 0):
            raise DataContractError("hac_max_lag must be None or an integer >= 0")

        universes = tuple(dict.fromkeys(str(u) for u in self.universes))
        if not universes:
            raise DataContractError("universes must be non-empty")
        object.__setattr__(self, "universes", universes)

        if not isinstance(self.cost_model, CostModel):
            raise DataContractError("cost_model must be a CostModel instance")


def _normalize_date_series(series: pd.Series) -> pd.Series:
    return pd.Series([iso_date(v) for v in series.tolist()], index=series.index, dtype="object")


def _normalize_code_series(series: pd.Series) -> pd.Series:
    return pd.Series([normalize_code(v) for v in series.tolist()], index=series.index, dtype="object")


def validate_factor_df(df: pd.DataFrame) -> pd.DataFrame:
    """Validate and normalize long-table factor DataFrame: date, stock_code, factor, value."""
    if not isinstance(df, pd.DataFrame):
        raise DataContractError("factor_df must be a pandas DataFrame")
    required = {"date", "stock_code", "factor", "value"}
    missing = required - set(df.columns)
    if missing:
        raise DataContractError(f"factor_df missing required columns: {sorted(missing)}")

    out = df[["date", "stock_code", "factor", "value"]].copy()
    if out.empty:
        out["value"] = out["value"].astype(float)
        return out

    out["date"] = _normalize_date_series(out["date"])
    out["stock_code"] = _normalize_code_series(out["stock_code"])
    if out["factor"].isna().any():
        raise DataContractError("factor_df contains null factor names")
    out["factor"] = out["factor"].astype(str)
    if (out["factor"].str.strip() == "").any():
        raise DataContractError("factor_df contains blank factor names")

    try:
        values = pd.to_numeric(out["value"], errors="raise").astype(float)
    except Exception as exc:
        raise DataContractError("factor_df 'value' column must be numeric") from exc
    out["value"] = values.where(np.isfinite(values), np.nan)

    if out.duplicated(subset=["date", "stock_code", "factor"]).any():
        raise DataContractError("factor_df contains duplicate (date, stock_code, factor) keys")
    return out


def _coerce_listed(value: Any) -> float:
    if value is None:
        return float("nan")
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, np.integer)):
        if int(value) in (0, 1):
            return float(value)
        raise DataContractError(f"listed must be 0, 1, bool, or NaN; got {value!r}")
    if isinstance(value, (float, np.floating)):
        if math.isnan(float(value)):
            return float("nan")
        if float(value) in (0.0, 1.0):
            return float(value)
        raise DataContractError(f"listed must be 0, 1, bool, or NaN; got {value!r}")
    raise DataContractError(f"listed must be 0, 1, bool, or NaN; got {value!r}")


def validate_market_df(df: pd.DataFrame) -> pd.DataFrame:
    """Validate and normalize long-table market DataFrame: date, stock_code, adj_close, listed."""
    if not isinstance(df, pd.DataFrame):
        raise DataContractError("market_df must be a pandas DataFrame")
    required = {"date", "stock_code", "adj_close", "listed"}
    missing = required - set(df.columns)
    if missing:
        raise DataContractError(f"market_df missing required columns: {sorted(missing)}")

    out = df[["date", "stock_code", "adj_close", "listed"]].copy()
    if out.empty:
        out["adj_close"] = out["adj_close"].astype(float)
        out["listed"] = out["listed"].astype(float)
        return out

    out["date"] = _normalize_date_series(out["date"])
    out["stock_code"] = _normalize_code_series(out["stock_code"])

    try:
        prices = pd.to_numeric(out["adj_close"], errors="raise").astype(float)
    except Exception as exc:
        raise DataContractError("market_df 'adj_close' column must be numeric") from exc
    out["adj_close"] = prices

    out["listed"] = pd.Series([_coerce_listed(v) for v in out["listed"].tolist()], index=out.index, dtype=float)

    if out.duplicated(subset=["date", "stock_code"]).any():
        raise DataContractError("market_df contains duplicate (date, stock_code) keys")
    return out


def validate_exposures_df(
    df: pd.DataFrame | None,
    barra_columns: Sequence[str] = (),
) -> pd.DataFrame | None:
    """Validate optional exposures DataFrame keyed by (date, stock_code)."""
    if df is None:
        return None
    if not isinstance(df, pd.DataFrame):
        raise DataContractError("exposures_df must be a pandas DataFrame or None")
    required = {"date", "stock_code"}
    missing = required - set(df.columns)
    if missing:
        raise DataContractError(f"exposures_df missing required columns: {sorted(missing)}")

    missing_barra = [c for c in barra_columns if c not in df.columns]
    if missing_barra:
        raise DataContractError(f"exposures_df missing requested barra columns: {missing_barra}")

    out = df.copy()
    if out.empty:
        return out

    out["date"] = _normalize_date_series(out["date"])
    out["stock_code"] = _normalize_code_series(out["stock_code"])
    if out.duplicated(subset=["date", "stock_code"]).any():
        raise DataContractError("exposures_df contains duplicate (date, stock_code) keys")

    if "float_cap" in out.columns:
        try:
            fc = pd.to_numeric(out["float_cap"], errors="raise").astype(float)
        except Exception as exc:
            raise DataContractError("exposures_df 'float_cap' must be numeric") from exc
        out["float_cap"] = fc.where(np.isfinite(fc), np.nan)

    for col in barra_columns:
        try:
            vals = pd.to_numeric(out[col], errors="raise").astype(float)
        except Exception as exc:
            raise DataContractError(f"exposures_df Barra column {col!r} must be numeric") from exc
        out[col] = vals.where(np.isfinite(vals), np.nan)

    return out
