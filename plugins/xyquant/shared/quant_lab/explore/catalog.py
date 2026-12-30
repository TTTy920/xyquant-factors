"""Feature identifiers, local data dependencies, and authorized factor groups."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class LocalFeature:
    formula: str
    columns: tuple[str, ...]
    minimum_sessions: int


def _local_catalog():
    close = ("adj_close",)
    amount = ("amount",)
    volume = ("volume",)
    turnover = ("turnover_rate",)
    rows = {}
    for days in (1, 5, 20, 60, 120, 240):
        rows[f"RTN_{days}D"] = LocalFeature(
            f"Close / close lagged {days} sessions - 1", close, days + 1
        )
    for days in (5, 20, 60):
        rows[f"Bias_{days}D"] = LocalFeature(
            f"Close / {days}-session mean close - 1", close, days
        )
    for days in (20, 60, 240):
        rows[f"Drawdown_{days}D"] = LocalFeature(
            f"Close / {days}-session maximum close - 1", close, days
        )
    for days in (20, 240):
        rows[f"Amount_{days}D_Avg"] = LocalFeature(
            f"{days}-session arithmetic mean of traded CNY amount", amount, days
        )
    rows["Amount_20D_240D_Avg"] = LocalFeature(
        "20-session mean amount / 240-session mean amount", amount, 240
    )
    rows["Vol_20D_240D_Avg"] = LocalFeature(
        "20-session mean volume / 240-session mean volume", volume, 240
    )
    rows["Vol_20D_CV"] = LocalFeature(
        "20-session population standard deviation of volume / 20-session mean volume",
        volume, 20,
    )
    for days in (20, 240):
        rows[f"Turnover_{days}D_Avg"] = LocalFeature(
            f"{days}-session mean daily decimal turnover rate", turnover, days
        )
    rows["Turnover_20D_240D_Avg"] = LocalFeature(
        "20-session mean turnover rate / 240-session mean turnover rate", turnover, 240
    )
    for days in (20, 240):
        rows[f"ILLIQ_{days}D"] = LocalFeature(
            f"{days}-session mean of abs(daily close return) / traded CNY amount",
            close + amount, days + 1,
        )
    for days in (5, 20, 60, 240):
        rows[f"Volatility_{days}D"] = LocalFeature(
            f"{days}-session population standard deviation of daily close returns",
            close, days + 1,
        )
    rows["MaxReturn_20D"] = LocalFeature(
        "Maximum daily close return over 20 sessions", close, 21
    )
    for days in (5, 20, 60):
        rows[f"Turnover_Close_{days}D_Corr"] = LocalFeature(
            f"{days}-session Pearson correlation of daily turnover rate and close",
            close + turnover, days,
        )
    rows["RSI_14D"] = LocalFeature(
        "Wilder RSI(14), SMA seed, 0 to 100, flat baseline 50", close, 15
    )
    rows["MACD_Hist_Close"] = LocalFeature(
        "2 * (EMA12(close) - EMA26(close) - EMA9(DIF)) / close, SMA-seeded EMAs",
        close, 34,
    )
    return MappingProxyType(rows)


PRICE_VOLUME_CATALOG = _local_catalog()
PRICE_VOLUME_FEATURES = tuple(PRICE_VOLUME_CATALOG)
MCP_ROLLING_FEATURES = frozenset((
    "Amount_20D_Avg", "Amount_240D_Avg", "Vol_20D_240D_Avg", "Vol_20D_CV",
    "Turnover_20D_Avg", "Turnover_240D_Avg", "ILLIQ_20D", "ILLIQ_240D",
    "Turnover_Close_5D_Corr", "Turnover_Close_20D_Corr", "Turnover_Close_60D_Corr",
))
MCP_ROLLING_RATIOS = MappingProxyType({
    "Amount_20D_240D_Avg": ("Amount_20D_Avg", "Amount_240D_Avg"),
    "Turnover_20D_240D_Avg": ("Turnover_20D_Avg", "Turnover_240D_Avg"),
})


def _names(value, field):
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field} must be a list of nonempty strings")
    if any(not isinstance(name, str) or not name.strip() for name in value):
        raise ValueError(f"{field} must be a list of nonempty strings")
    return tuple(value)


def resolve_features(config, state):
    """Expand named groups using only canonical local or verified factor metadata."""
    groups = _names(config.get("feature_groups"), "feature_groups")
    explicit = _names(config.get("features"), "features")
    authorized = state.get("data_manifest", {}).get("authorized_factors")
    if isinstance(authorized, str):
        raise ValueError("authorized_factors must contain individual factor names")
    authorized = set(authorized) if authorized is not None else None
    external = state.get("factor_metadata", {})
    if not isinstance(external, Mapping):
        raise ValueError("factor_metadata must map factor names to verified metadata")
    external = {
        name: entry for name, entry in external.items()
        if isinstance(entry, Mapping) and (
            name in authorized if authorized is not None else entry.get("authorized") is True
        )
    }
    if authorized is not None:
        for name in sorted(authorized):
            external.setdefault(name, {})

    requested = [(name, None) for name in explicit]
    for group in groups:
        if group == "price_volume":
            requested.extend((name, group) for name in PRICE_VOLUME_FEATURES)
            continue
        members = [
            name for name, entry in sorted(external.items())
            if entry.get("verified") is True
            and (
                group == entry.get("category")
                or group in _names(entry.get("groups"), "factor metadata groups")
            )
        ]
        if not members:
            raise ValueError(f"feature group has no verified authorized members: {group}")
        requested.extend((name, group) for name in members)
    if not requested:
        raise ValueError("select at least one feature or feature group")
    selected = tuple(dict.fromkeys(name for name, _ in requested))
    collisions = set(selected).intersection({"date", "stock_code"})
    if collisions:
        raise ValueError(f"reserved feature names: {sorted(collisions)}")

    metadata = {}
    for name in selected:
        if name in PRICE_VOLUME_CATALOG:
            spec = PRICE_VOLUME_CATALOG[name]
            metadata[name] = {
                "source": "local_price_volume",
                "formula": spec.formula,
                "required_columns": list(spec.columns),
                "minimum_sessions": spec.minimum_sessions,
            }
        elif name in external:
            entry = external[name]
            days = 0
            if entry.get("verified") is True and entry.get("authorized") is True:
                days = entry.get("carry_forward_max_days", 0)
                if type(days) is not int or days < 0:
                    raise ValueError("carry_forward_max_days must be a nonnegative integer")
                if entry.get("category") == "price_volume" or "price_volume" in _names(
                    entry.get("groups"), "factor metadata groups"
                ):
                    days = 0
            metadata[name] = {
                "source": "authorized_factor",
                "category": entry.get("category"),
                "version": entry.get("version"),
                "carry_forward_max_days": days,
                "availability_rule": "latest_disclosed_observation" if days else "same_session",
            }
        else:
            metadata[name] = {"source": "unverified", "reason": "unknown_or_unauthorized"}
    return {
        "selected_features": selected,
        "feature_catalog": metadata,
        "feature_requests": tuple(requested),
    }
