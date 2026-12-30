"""Data quality audit: point-in-time endpoints, denominators, missingness, versions, and limitations."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .contracts import BARRA_STYLE_COLUMNS, DatasetProvenance, SnapshotMeta


@dataclass(frozen=True)
class DataQualityAudit:
    """Structured, JSON-safe data quality and limitation audit report."""

    as_of_date: str | None
    snapshot_version: str | None
    calendar_through: str | None
    price_through: str | None
    date_range: tuple[str | None, str | None]
    sample_denominators: dict[str, Any]
    missingness: dict[str, Any]
    integrity: dict[str, Any]
    universe_diagnostics: dict[str, Any]
    versions: dict[str, Any]
    limitations: tuple[str, ...]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_date": self.as_of_date,
            "snapshot_version": self.snapshot_version,
            "calendar_through": self.calendar_through,
            "price_through": self.price_through,
            "date_range": list(self.date_range),
            "sample_denominators": dict(self.sample_denominators),
            "missingness": dict(self.missingness),
            "integrity": dict(self.integrity),
            "universe_diagnostics": dict(self.universe_diagnostics),
            "versions": dict(self.versions),
            "limitations": list(self.limitations),
            "warnings": list(self.warnings),
        }


def audit_dataset_bundle(
    factor_df: pd.DataFrame,
    market_df: pd.DataFrame,
    *,
    calendar: Sequence[str] | None = None,
    exposures_df: pd.DataFrame | None = None,
    snapshot_meta: SnapshotMeta | None = None,
    provenance: Mapping[str, DatasetProvenance | Mapping[str, Any]] | None = None,
    universe_diagnostics: Mapping[str, Any] | None = None,
    extra_warnings: Sequence[str] = (),
) -> DataQualityAudit:
    """Compute a complete point-in-time data quality audit for a loaded Factor Lab bundle."""
    warnings: list[str] = list(extra_warnings)

    # Date range and denominators
    f_dates = sorted(factor_df["date"].unique().tolist()) if not factor_df.empty else []
    m_dates = sorted(market_df["date"].unique().tolist()) if not market_df.empty else []
    all_dates = sorted(set(f_dates) | set(m_dates))
    date_range = (all_dates[0], all_dates[-1]) if all_dates else (None, None)

    n_factors = int(factor_df["factor"].nunique()) if not factor_df.empty else 0
    factor_names = sorted(factor_df["factor"].unique().tolist()) if not factor_df.empty else []
    n_factor_rows = int(len(factor_df))
    n_market_rows = int(len(market_df))
    n_factor_stocks = int(factor_df["stock_code"].nunique()) if not factor_df.empty else 0
    n_market_stocks = int(market_df["stock_code"].nunique()) if not market_df.empty else 0

    # Per-factor missingness and coverage
    factor_missing_by_name: dict[str, dict[str, Any]] = {}
    if not factor_df.empty:
        for fname, grp in factor_df.groupby("factor", sort=True):
            vals = grp["value"].to_numpy(dtype="float64", copy=False)
            n_tot = int(len(vals))
            n_finite = int(np.isfinite(vals).sum())
            n_miss = n_tot - n_finite
            per_day = grp.groupby("date")["stock_code"].nunique()
            factor_missing_by_name[str(fname)] = {
                "rows": n_tot,
                "dates": int(len(per_day)),
                "min_stocks_per_day": int(per_day.min()) if len(per_day) else 0,
                "max_stocks_per_day": int(per_day.max()) if len(per_day) else 0,
                "missing_count": n_miss,
                "missing_rate": float(n_miss / n_tot) if n_tot else 0.0,
            }

    # Market missingness & listed unknown preservation
    if not market_df.empty:
        prices = market_df["adj_close"].to_numpy(dtype="float64", copy=False)
        n_price_nonfinite = int((~np.isfinite(prices)).sum())
        n_price_nonpositive = int((np.isfinite(prices) & (prices <= 0)).sum())
        listed_vals = market_df["listed"].to_numpy(dtype="float64", copy=False)
        n_listed_unknown = int(np.isnan(listed_vals).sum())
        n_listed_active = int((listed_vals == 1.0).sum())
        n_listed_inactive = int((listed_vals == 0.0).sum())
    else:
        n_price_nonfinite = n_price_nonpositive = 0
        n_listed_unknown = n_listed_active = n_listed_inactive = 0

    if n_listed_unknown > 0:
        warnings.append(
            f"listed-history contains {n_listed_unknown} unknown (NaN) stock-day entries; "
            "preserved as NaN and never coerced to 0"
        )
    if n_price_nonpositive > 0:
        warnings.append(f"adjusted-prices contains {n_price_nonpositive} non-positive price entries")

    # Exposure missingness
    exposure_missing: dict[str, Any] = {}
    if exposures_df is not None and not exposures_df.empty:
        n_exp = int(len(exposures_df))
        if "industry" in exposures_df.columns:
            ind_miss = int(exposures_df["industry"].isna().sum())
            exposure_missing["industry"] = {
                "rows": n_exp,
                "missing_count": ind_miss,
                "missing_rate": float(ind_miss / n_exp),
            }
        if "float_cap" in exposures_df.columns:
            fc = exposures_df["float_cap"].to_numpy(dtype="float64", copy=False)
            fc_miss = int((~np.isfinite(fc) | (fc <= 0)).sum())
            exposure_missing["float_cap"] = {
                "rows": n_exp,
                "missing_count": fc_miss,
                "missing_rate": float(fc_miss / n_exp),
            }
        barra_cols = [c for c in BARRA_STYLE_COLUMNS if c in exposures_df.columns]
        if barra_cols:
            barra_miss: dict[str, float] = {}
            for col in barra_cols:
                arr = exposures_df[col].to_numpy(dtype="float64", copy=False)
                barra_miss[col] = float((~np.isfinite(arr)).sum() / n_exp)
            exposure_missing["barra"] = barra_miss

    # Integrity checks
    f_dup = int(factor_df.duplicated(subset=["date", "stock_code", "factor"]).sum()) if not factor_df.empty else 0
    m_dup = int(market_df.duplicated(subset=["date", "stock_code"]).sum()) if not market_df.empty else 0
    e_dup = (
        int(exposures_df.duplicated(subset=["date", "stock_code"]).sum())
        if exposures_df is not None and not exposures_df.empty
        else 0
    )

    # Versions & limitations
    versions_out: dict[str, Any] = {}
    limitations: list[str] = [
        "Factor exports carry observation dates only without intraday/disclosure timestamps; "
        "no lookahead is enforced relative to trading calendar and snapshot dates.",
        "Close-to-close execution assumes proportional turnover cost and ignores limit-up/down, "
        "suspension, delisting settlement, and market impact.",
    ]
    if calendar is None:
        limitations.append("Trading calendar was not explicitly provided; derived from market price dates.")

    if provenance:
        for name, item in provenance.items():
            if isinstance(item, DatasetProvenance):
                versions_out[name] = item.to_dict()
                for gap in item.known_gaps:
                    if gap not in limitations:
                        limitations.append(gap)
            else:
                versions_out[name] = dict(item)

    if snapshot_meta and snapshot_meta.notes:
        for note in snapshot_meta.notes:
            if note not in limitations:
                limitations.append(note)

    return DataQualityAudit(
        as_of_date=snapshot_meta.as_of_date if snapshot_meta else date_range[1],
        snapshot_version=snapshot_meta.snapshot_version if snapshot_meta else None,
        calendar_through=snapshot_meta.calendar_through if snapshot_meta else (calendar[-1] if calendar else None),
        price_through=snapshot_meta.price_through if snapshot_meta else (m_dates[-1] if m_dates else None),
        date_range=date_range,
        sample_denominators={
            "n_factors": n_factors,
            "factors": factor_names,
            "n_factor_rows": n_factor_rows,
            "n_factor_dates": len(f_dates),
            "n_factor_stocks": n_factor_stocks,
            "n_market_rows": n_market_rows,
            "n_market_dates": len(m_dates),
            "n_market_stocks": n_market_stocks,
            "n_calendar_dates": len(calendar) if calendar is not None else 0,
            "n_exposure_rows": int(len(exposures_df)) if exposures_df is not None else 0,
        },
        missingness={
            "factors": factor_missing_by_name,
            "market": {
                "price_nonfinite_count": n_price_nonfinite,
                "price_nonpositive_count": n_price_nonpositive,
                "listed_active_count": n_listed_active,
                "listed_inactive_count": n_listed_inactive,
                "listed_unknown_count": n_listed_unknown,
            },
            "exposures": exposure_missing,
        },
        integrity={
            "factor_duplicate_keys": f_dup,
            "market_duplicate_keys": m_dup,
            "exposure_duplicate_keys": e_dup,
            "is_clean": f_dup == 0 and m_dup == 0 and e_dup == 0,
        },
        universe_diagnostics=dict(universe_diagnostics or {}),
        versions=versions_out,
        limitations=tuple(limitations),
        warnings=tuple(warnings),
    )
