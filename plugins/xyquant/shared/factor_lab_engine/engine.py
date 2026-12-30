"""High-level FactorLabEngine facade for multi-factor, multi-universe, multi-neutralization research."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .calendar import (
    select_observation_dates,
    select_rebalance_dates,
    validate_calendar,
)
from .contracts import (
    DataContractError,
    LabConfig,
    SnapshotMeta,
    iso_date,
    normalize_code,
    validate_exposures_df,
    validate_factor_df,
    validate_market_df,
)
from .ic_stats import (
    AutocorrResult,
    ICAnalysisResult,
    compute_factor_autocorrelation,
    compute_ic_decay,
)
from .legacy_compat import LegacyParityResult, run_legacy_rankic_comparison
from .neutralize import neutralize_panel
from .portfolio import QuantileBacktestResult, run_quantile_backtest


@dataclass
class ModeUniverseResult:
    """Full research output for a single (universe, neutralization_mode) slice."""

    universe: str
    neutralization_mode: str
    neutralization_diagnostics: pd.DataFrame
    ic_by_horizon: dict[int, ICAnalysisResult]
    ic_decay: pd.DataFrame
    autocorrelation: AutocorrResult
    quantiles: dict[int, QuantileBacktestResult]
    legacy_parity: LegacyParityResult | None
    warnings: list[str]


@dataclass
class FactorResearchResult:
    """Complete factor research bundle across configured universes and neutralizations."""

    factor_name: str
    config: LabConfig
    metadata: dict[str, Any]
    results: dict[tuple[str, str], ModeUniverseResult]

    def get(self, universe: str = "all_a", mode: str = "raw") -> ModeUniverseResult:
        key = (universe, mode)
        if key not in self.results:
            raise KeyError(f"Result slice {key!r} not found; available: {sorted(self.results.keys())}")
        return self.results[key]

    def summary_table(self) -> pd.DataFrame:
        """Compact summary across all (universe, neutralization_mode, horizon) combinations."""
        rows: list[dict[str, Any]] = []
        for (univ, mode), res in self.results.items():
            for h, ic_res in res.ic_by_horizon.items():
                row = {
                    "factor_name": self.factor_name,
                    "universe": univ,
                    "neutralization_mode": mode,
                    "horizon": h,
                }
                row.update(ic_res.summary)
                # Attach 5-group / first quantile monotonicity if present
                if res.quantiles:
                    q_key = 5 if 5 in res.quantiles else next(iter(res.quantiles))
                    q_res = res.quantiles[q_key]
                    row["quantile_groups"] = q_key
                    row["monotonicity_spearman_gross"] = q_res.monotonicity.get("gross_spearman")
                    row["monotonicity_spearman_net"] = q_res.monotonicity.get("net_spearman")
                    row["top_bottom_spread_gross_ann"] = q_res.monotonicity.get("top_bottom_spread_gross_ann")
                    row["top_bottom_spread_net_ann"] = q_res.monotonicity.get("top_bottom_spread_net_ann")
                rows.append(row)
        return pd.DataFrame(rows)

    def to_downstream_payload(
        self,
        universe: str = "all_a",
        mode: str = "raw",
        horizon: int | None = None,
    ) -> dict[str, Any]:
        """Export structured payload for factor-selection, factor-synthesis, factor-screening & backtest."""
        slice_res = self.get(universe=universe, mode=mode)
        target_h = horizon if horizon is not None else self.config.horizons[0]
        if target_h not in slice_res.ic_by_horizon:
            raise KeyError(f"Horizon {target_h} not found; available: {sorted(slice_res.ic_by_horizon.keys())}")
        ic_res = slice_res.ic_by_horizon[target_h]

        quantile_summary: dict[int, dict[str, Any]] = {}
        portfolio_daily_returns: dict[int, pd.DataFrame] = {}
        rebalance_log: dict[int, pd.DataFrame] = {}
        unpriceable_events: dict[int, pd.DataFrame] = {}
        portfolio_status: dict[int, str] = {}
        for q, q_res in slice_res.quantiles.items():
            quantile_summary[q] = {
                "status": q_res.status,
                "leg_status": q_res.leg_status,
                "group_summary": q_res.group_summary,
                "monotonicity": q_res.monotonicity,
                "portfolio_summary": q_res.portfolio_summary,
                "rebalance_log": q_res.rebalance_log,
                "unpriceable_events": q_res.unpriceable_events,
                "benchmark_info": q_res.benchmark_info,
                "cost_model": q_res.cost_model,
            }
            portfolio_daily_returns[q] = q_res.daily_returns
            rebalance_log[q] = q_res.rebalance_log
            unpriceable_events[q] = q_res.unpriceable_events
            portfolio_status[q] = q_res.status

        mature_ends = (
            ic_res.period_df.loc[ic_res.period_df["is_mature"], "return_end_date"].dropna()
            if not ic_res.period_df.empty
            else pd.Series(dtype=object)
        )
        return_endpoints = {
            "obs_date_range": (
                [str(ic_res.period_df["signal_date"].iloc[0]), str(ic_res.period_df["signal_date"].iloc[-1])]
                if not ic_res.period_df.empty
                else None
            ),
            "return_end_range": [str(mature_ends.min()), str(mature_ends.max())] if not mature_ends.empty else None,
            "price_through": self.metadata.get("price_through"),
            "valid_periods": ic_res.summary.get("valid_periods", 0),
            "invalid_periods": ic_res.summary.get("invalid_periods", 0),
            "immature_periods": ic_res.summary.get("immature_periods", 0),
            "total_undeterminable_return_obs": ic_res.summary.get("total_undeterminable_return_obs", 0),
        }

        return {
            "factor_name": self.factor_name,
            "universe": universe,
            "neutralization_mode": mode,
            "horizon": target_h,
            "period_ic": ic_res.period_df,
            "ic_summary": ic_res.summary,
            "ic_decay": slice_res.ic_decay,
            "cumulative_ic": ic_res.cumulative_ic,
            "rolling_ic": ic_res.rolling_ic,
            "yearly_stability": ic_res.yearly_stability,
            "recent_stability": ic_res.recent_stability,
            "autocorrelation_summary": slice_res.autocorrelation.summary_df,
            "neutralization_diagnostics": slice_res.neutralization_diagnostics,
            "quantile_summary": quantile_summary,
            "portfolio_daily_returns": portfolio_daily_returns,
            "rebalance_log": rebalance_log,
            "unpriceable_events": unpriceable_events,
            "portfolio_status": portfolio_status,
            "return_endpoints": return_endpoints,
            "legacy_parity": slice_res.legacy_parity,
            "metadata": dict(self.metadata),
            "warnings": list(self.metadata.get("warnings", [])) + list(slice_res.warnings),
        }


def _parse_benchmark(benchmark_df: pd.DataFrame | None) -> pd.Series | None:
    if benchmark_df is None:
        return None
    if not isinstance(benchmark_df, pd.DataFrame):
        raise DataContractError("benchmark_df must be a DataFrame or None")
    if "date" not in benchmark_df.columns:
        raise DataContractError("benchmark_df must contain a 'date' column")
    df = benchmark_df.copy()
    df["date"] = [iso_date(v) for v in df["date"].tolist()]
    if df["date"].duplicated().any():
        raise DataContractError("benchmark_df contains duplicate dates")
    df = df.sort_values("date")

    if "return" in df.columns:
        ret = pd.to_numeric(df["return"], errors="raise").astype(float)
        return pd.Series(ret.to_numpy(dtype=float), index=df["date"].tolist(), dtype=float)
    if "close" in df.columns:
        close = pd.to_numeric(df["close"], errors="raise").astype(float)
        if (close <= 0).any() or (~np.isfinite(close)).any():
            raise DataContractError("benchmark_df 'close' must be finite and positive")
        ret = close.pct_change()
        return pd.Series(ret.to_numpy(dtype=float), index=df["date"].tolist(), dtype=float)
    raise DataContractError("benchmark_df must contain either 'return' or 'close' column")


class FactorLabEngine:
    """Reusable, modular single/multi-factor research engine."""

    def __init__(
        self,
        factor_df: pd.DataFrame,
        market_df: pd.DataFrame,
        *,
        calendar: Sequence[str] | None = None,
        exposures_df: pd.DataFrame | None = None,
        universes: Mapping[str, Sequence[str] | pd.DataFrame] | None = None,
        benchmark_df: pd.DataFrame | None = None,
        snapshot_meta: SnapshotMeta | None = None,
        authorized_codes: Sequence[str] | None = None,
    ) -> None:
        self.factor_df = validate_factor_df(factor_df)
        self.market_df = validate_market_df(market_df)
        self.exposures_df = validate_exposures_df(exposures_df)
        self.snapshot_meta = snapshot_meta if snapshot_meta is not None else SnapshotMeta()
        self.authorized_codes = (
            tuple(sorted(set(normalize_code(c) for c in authorized_codes)))
            if authorized_codes is not None
            else None
        )

        self._base_warnings: list[str] = []
        if calendar is not None:
            self.calendar = validate_calendar(calendar)
            self._calendar_source = "explicit"
        else:
            mkt_dates = sorted(self.market_df["date"].unique().tolist())
            if not mkt_dates:
                raise DataContractError("Cannot derive calendar from empty market_df")
            self.calendar = validate_calendar(mkt_dates)
            self._calendar_source = "derived_from_market_df"
            self._base_warnings.append(
                "Trading calendar was derived from market_df dates rather than an independent official calendar."
            )

        self.price_wide = (
            self.market_df.pivot(index="date", columns="stock_code", values="adj_close")
            .sort_index()
            .astype(float)
        )
        self.listed_wide = (
            self.market_df.pivot(index="date", columns="stock_code", values="listed")
            .sort_index()
            .astype(float)
        )

        self.industry_wide: pd.DataFrame | None = None
        self.float_cap_wide: pd.DataFrame | None = None
        self._barra_cache: dict[str, pd.DataFrame] = {}
        if self.exposures_df is not None and not self.exposures_df.empty:
            if "industry" in self.exposures_df.columns:
                self.industry_wide = self.exposures_df.pivot(
                    index="date", columns="stock_code", values="industry"
                ).sort_index()
            if "float_cap" in self.exposures_df.columns:
                self.float_cap_wide = (
                    self.exposures_df.pivot(index="date", columns="stock_code", values="float_cap")
                    .sort_index()
                    .astype(float)
                )

        self.benchmark_returns = _parse_benchmark(benchmark_df)
        self._universes_raw: dict[str, Sequence[str] | pd.DataFrame] = dict(universes) if universes else {}
        self._universe_masks: dict[str, pd.DataFrame | None] = {"all_a": None}
        for name, spec in self._universes_raw.items():
            self._universe_masks[name] = self._build_universe_mask(name, spec)

        self._factor_names = sorted(self.factor_df["factor"].unique().tolist())

    @property
    def available_factors(self) -> list[str]:
        return list(self._factor_names)

    @property
    def available_universes(self) -> list[str]:
        return sorted(self._universe_masks.keys())

    def _build_universe_mask(self, name: str, spec: Sequence[str] | pd.DataFrame) -> pd.DataFrame:
        if isinstance(spec, pd.DataFrame):
            required = {"date", "stock_code", "in_universe"}
            missing = required - set(spec.columns)
            if missing:
                raise DataContractError(f"Universe {name!r} DataFrame missing columns: {sorted(missing)}")
            df = spec[["date", "stock_code", "in_universe"]].copy()
            df["date"] = [iso_date(v) for v in df["date"].tolist()]
            df["stock_code"] = [normalize_code(v) for v in df["stock_code"].tolist()]
            if df.duplicated(subset=["date", "stock_code"]).any():
                raise DataContractError(f"Universe {name!r} contains duplicate (date, stock_code) keys")
            df["in_universe"] = df["in_universe"].fillna(0).astype(bool)
            return df.pivot(index="date", columns="stock_code", values="in_universe").fillna(False).sort_index()
        codes = sorted(set(normalize_code(c) for c in spec))
        if not codes:
            raise DataContractError(f"Static universe {name!r} must be non-empty")
        return pd.DataFrame(True, index=self.calendar, columns=codes, dtype=bool)

    def _get_factor_wide(self, factor_name: str) -> pd.DataFrame:
        sub = self.factor_df.loc[self.factor_df["factor"] == factor_name]
        if sub.empty:
            raise DataContractError(f"Factor {factor_name!r} not found in factor_df")
        return sub.pivot(index="date", columns="stock_code", values="value").sort_index().astype(float)

    def _get_barra_panels(self, barra_columns: Sequence[str]) -> dict[str, pd.DataFrame] | None:
        if not barra_columns:
            return None
        if self.exposures_df is None:
            raise DataContractError("Barra neutralization requested but exposures_df was not provided")
        missing = [c for c in barra_columns if c not in self.exposures_df.columns]
        if missing:
            raise DataContractError(f"exposures_df missing requested Barra columns: {missing}")
        panels: dict[str, pd.DataFrame] = {}
        for col in barra_columns:
            if col not in self._barra_cache:
                vals = pd.to_numeric(self.exposures_df[col], errors="raise").astype(float)
                tmp = self.exposures_df[["date", "stock_code"]].copy()
                tmp[col] = vals.where(np.isfinite(vals), np.nan)
                self._barra_cache[col] = tmp.pivot(index="date", columns="stock_code", values=col).sort_index()
            panels[col] = self._barra_cache[col]
        return panels

    def evaluate_factor(self, factor_name: str, config: LabConfig) -> FactorResearchResult:
        """Run full modular research pipeline for one factor across universes and neutralizations."""
        factor_wide = self._get_factor_wide(factor_name)
        cal_through = self.snapshot_meta.calendar_through or self.calendar[-1]
        price_through = self.snapshot_meta.price_through or (
            str(self.price_wide.index[-1]) if not self.price_wide.empty else self.calendar[-1]
        )
        start = config.start or self.calendar[0]
        end = config.end or min(self.calendar[-1], cal_through)

        obs_dates = select_observation_dates(
            self.calendar,
            start,
            end,
            config.obs_freq,
            calendar_through=cal_through,
            closed_natural_periods=config.closed_natural_periods,
        )
        rebalance_dates = select_rebalance_dates(
            self.calendar,
            start,
            end,
            config.rebalance_freq,
            every_n=config.rebalance_every_n,
            calendar_through=cal_through,
        )

        # Validate requested universes up front
        for u in config.universes:
            if u not in self._universe_masks:
                raise DataContractError(f"Unknown universe {u!r}; available: {self.available_universes}")

        barra_panels = self._get_barra_panels(config.barra_columns) if any(
            m in ("barra", "industry_barra") for m in config.neutralization_modes
        ) else None

        # Pre-compute neutralized panels once per mode (shared across universes if needed,
        # or neutralized within each universe so OLS regression uses exact universe sample!)
        results: dict[tuple[str, str], ModeUniverseResult] = {}
        all_return_ends: list[str] = []

        for univ in config.universes:
            u_mask = self._universe_masks[univ]
            listed_aligned = self.listed_wide.reindex(index=factor_wide.index, columns=factor_wide.columns)
            # Restrict factor panel to universe membership intersected with listed == 1 strictly at signal_date
            if u_mask is not None:
                aligned_mask = u_mask.reindex(index=factor_wide.index, columns=factor_wide.columns, fill_value=False)
                univ_factor_raw = factor_wide.where(aligned_mask & (listed_aligned == 1.0), np.nan)
            else:
                univ_factor_raw = factor_wide.where(listed_aligned == 1.0, np.nan)

            for mode in config.neutralization_modes:
                slice_warnings: list[str] = []
                if mode == "raw":
                    fac_panel = factor_wide
                    _, neut_diag = neutralize_panel(univ_factor_raw, mode="raw", min_stocks=config.min_stocks)
                else:
                    fac_panel, neut_diag = neutralize_panel(
                        univ_factor_raw,
                        mode=mode,
                        industry_wide=self.industry_wide,
                        float_cap_wide=self.float_cap_wide,
                        barra_panels=barra_panels,
                        min_stocks=config.min_stocks,
                    )

                ic_by_h, ic_decay = compute_ic_decay(
                    fac_panel,
                    self.price_wide,
                    self.listed_wide,
                    self.calendar,
                    obs_dates,
                    config.horizons,
                    obs_freq=config.obs_freq,
                    price_through=price_through,
                    execution_mode=config.execution_mode,
                    universe_mask=u_mask,
                    min_stocks=config.min_stocks,
                    authorized_codes=self.authorized_codes,
                    overlap_lag=config.hac_max_lag,
                    rolling_window=config.rolling_window,
                    recent_window=config.recent_window,
                )

                for h_key, ic_res in ic_by_h.items():
                    mature_ends = ic_res.period_df.loc[ic_res.period_df["is_mature"], "return_end_date"].dropna()
                    if not mature_ends.empty:
                        all_return_ends.extend([str(mature_ends.min()), str(mature_ends.max())])
                    undet_obs = ic_res.summary.get("total_undeterminable_return_obs", 0)
                    if undet_obs > 0:
                        slice_warnings.append(
                            f"Horizon {h_key}: excluded {undet_obs} stock-period observations with stale prices "
                            "where exit-date listing status was delisted (0) or unknown (NaN); "
                            "formation pool remained strictly point-in-time at signal_date."
                        )

                autocorr = compute_factor_autocorrelation(
                    fac_panel,
                    obs_dates,
                    lags=config.autocorr_lags,
                    universe_mask=u_mask,
                    min_stocks=config.min_stocks,
                )

                quant_results: dict[int, QuantileBacktestResult] = {}
                for q in config.quantiles:
                    q_res = run_quantile_backtest(
                        fac_panel,
                        self.price_wide,
                        self.listed_wide,
                        self.calendar,
                        rebalance_dates,
                        n_groups=q,
                        universe_mask=u_mask,
                        direction=config.direction,
                        min_stocks=config.min_stocks,
                        cost_model=config.cost_model,
                        benchmark_returns=self.benchmark_returns,
                        benchmark_name=config.benchmark_name,
                        execution_mode=config.execution_mode,
                        authorized_codes=self.authorized_codes,
                        price_through=price_through,
                    )
                    quant_results[q] = q_res

                legacy_parity: LegacyParityResult | None = None
                if config.include_legacy_rankic and mode == "raw":
                    if univ == "all_a":
                        legacy_parity = run_legacy_rankic_comparison(
                            factor_wide,
                            self.price_wide,
                            self.listed_wide,
                            self.calendar,
                            factor_name=factor_name,
                            start=start,
                            end=end,
                            frequency=config.obs_freq,
                            pool="all_a",
                            min_stocks=config.min_stocks,
                            calendar_through=cal_through,
                            price_through=price_through,
                            authorized_codes=self.authorized_codes,
                        )
                    elif univ in self._universes_raw and not isinstance(self._universes_raw[univ], pd.DataFrame):
                        legacy_parity = run_legacy_rankic_comparison(
                            factor_wide,
                            self.price_wide,
                            self.listed_wide,
                            self.calendar,
                            factor_name=factor_name,
                            start=start,
                            end=end,
                            frequency=config.obs_freq,
                            pool="custom",
                            codes=self._universes_raw[univ],
                            min_stocks=config.min_stocks,
                            calendar_through=cal_through,
                            price_through=price_through,
                            authorized_codes=self.authorized_codes,
                        )

                results[(univ, mode)] = ModeUniverseResult(
                    universe=univ,
                    neutralization_mode=mode,
                    neutralization_diagnostics=neut_diag,
                    ic_by_horizon=ic_by_h,
                    ic_decay=ic_decay,
                    autocorrelation=autocorr,
                    quantiles=quant_results,
                    legacy_parity=legacy_parity,
                    warnings=slice_warnings,
                )

        # Build comprehensive research metadata
        total_factor_cells = int(factor_wide.size)
        missing_factor_cells = int(factor_wide.isna().sum().sum())
        benchmark_info = (
            {
                "benchmark_kind": "supplied_benchmark",
                "is_official_index": True,
                "benchmark_label": config.benchmark_name or "supplied_benchmark",
            }
            if self.benchmark_returns is not None
            else {
                "benchmark_kind": "same_universe_equal_weight",
                "is_official_index": False,
                "benchmark_label": "同股票池等权对照（非官方指数基准）",
            }
        )

        metadata = {
            "as_of_date": self.snapshot_meta.as_of_date or price_through,
            "snapshot_version": self.snapshot_meta.snapshot_version,
            "data_origin": self.snapshot_meta.data_origin,
            "calendar_source": self._calendar_source,
            "calendar_through": cal_through,
            "price_through": price_through,
            "requested_range": [start, end],
            "obs_date_range": [obs_dates[0], obs_dates[-1]] if obs_dates else None,
            "obs_date_count": len(obs_dates),
            "rebalance_date_count": len(rebalance_dates),
            "return_end_range": [min(all_return_ends), max(all_return_ends)] if all_return_ends else None,
            "sample_denominators": {
                "total_stocks_in_market": int(self.price_wide.shape[1]),
                "total_dates_in_calendar": int(len(self.calendar)),
                "min_stocks_threshold": int(config.min_stocks),
            },
            "missingness": {
                "factor_total_cells": total_factor_cells,
                "factor_missing_cells": missing_factor_cells,
                "factor_missing_ratio": float(missing_factor_cells / total_factor_cells) if total_factor_cells else 0.0,
            },
            "cost_limitations": config.cost_model.to_dict(),
            "benchmark_info": benchmark_info,
            "snapshot_notes": list(self.snapshot_meta.notes),
            "warnings": list(self._base_warnings),
        }

        return FactorResearchResult(
            factor_name=factor_name,
            config=config,
            metadata=metadata,
            results=results,
        )

    def evaluate_factors(
        self,
        factor_names: Sequence[str],
        config: LabConfig,
    ) -> dict[str, FactorResearchResult]:
        """Evaluate multiple factors under the same LabConfig."""
        return {name: self.evaluate_factor(name, config) for name in factor_names}

    def compare_neutralizations(
        self,
        factor_name: str,
        config: LabConfig,
        *,
        universe: str = "all_a",
    ) -> pd.DataFrame:
        """Compare raw vs neutralized results side-by-side for a single universe."""
        sub_cfg = LabConfig(**{**config.__dict__, "universes": (universe,)})
        res = self.evaluate_factor(factor_name, sub_cfg)
        return res.summary_table()

    def compare_universes(
        self,
        factor_name: str,
        config: LabConfig,
        *,
        mode: str = "raw",
    ) -> pd.DataFrame:
        """Compare factor behavior across multiple stock universes side-by-side."""
        sub_cfg = LabConfig(**{**config.__dict__, "neutralization_modes": (mode,)})
        res = self.evaluate_factor(factor_name, sub_cfg)
        return res.summary_table()

    def run_legacy_parity(
        self,
        factor_name: str,
        *,
        start: str,
        end: str,
        frequency: str,
        pool: str = "all_a",
        codes: Sequence[str] = (),
        min_stocks: int = 20,
    ) -> LegacyParityResult:
        """Direct legacy RankIC numerical comparison for a factor."""
        factor_wide = self._get_factor_wide(factor_name)
        return run_legacy_rankic_comparison(
            factor_wide,
            self.price_wide,
            self.listed_wide,
            self.calendar,
            factor_name=factor_name,
            start=start,
            end=end,
            frequency=frequency,
            pool=pool,
            codes=codes,
            min_stocks=min_stocks,
            calendar_through=self.snapshot_meta.calendar_through or self.calendar[-1],
            price_through=self.snapshot_meta.price_through or str(self.price_wide.index[-1]),
            authorized_codes=self.authorized_codes,
        )
