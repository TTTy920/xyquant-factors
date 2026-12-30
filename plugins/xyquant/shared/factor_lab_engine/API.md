# Factor Lab Engine Public API Specification (Frozen v1.0)

Package path: `plugins/xyquant/shared/factor_lab_engine`
Runtime dependencies: Python 3.10+, `numpy`, `pandas` (zero `scipy`/`statsmodels` dependency).

This specification is frozen for downstream consumers (`factor-rankic` upgrade, `factor-selection`, `factor-synthesis`, `factor-screening`, and backtesting).

---

## 1. Unified Logical Input Contract

Raw field conversion (e.g. `stock_cd -> stock_code`, `alpha -> value`, HDF5/Parquet decoding) is owned by the data layer. `factor_lab_engine` consumes normalized logical tables:

### 1.1 `factor_df` (Long Table, Required)
| Column | Type | Required | Rules |
|---|---|---|---|
| `date` | `str` (ISO `YYYY-MM-DD`) | Yes | No intraday timestamps; validated strictly. |
| `stock_code` | `str` | Yes | Exchange-suffixed A-share code (`000001.SZ`, `600000.SH`, `830799.BJ`). |
| `factor` | `str` | Yes | Unique factor identifier. |
| `value` | `float` | Yes | Numeric; `NaN`/`Inf` treated as missing, never forward-filled. |

Duplicate `(date, stock_code, factor)` keys raise `DataContractError`.

### 1.2 `market_df` (Long Table, Required)
| Column | Type | Required | Rules |
|---|---|---|---|
| `date` | `str` (ISO `YYYY-MM-DD`) | Yes | Trading date. |
| `stock_code` | `str` | Yes | Exchange-suffixed code. |
| `adj_close` | `float` | Yes | Consistent adjusted close price snapshot; must be finite and `> 0` to be valid. |
| `listed` | `int` / `float` / `bool` | Yes | `1`/`True` = listed on `date`, `0`/`False` = not listed, `NaN` = unknown (counted as `unknown_universe`, never coerced to 0). |

Duplicate `(date, stock_code)` keys raise `DataContractError`.

### 1.3 Optional Inputs
- `calendar`: `Sequence[str]` of unique ISO trading dates. If omitted, derived from sorted unique `market_df["date"]` with an explicit limitation warning.
- `exposures_df`: Long table keyed by `(date, stock_code)` with optional columns:
  - `industry` (`str` / category)
  - `float_cap` (`float`, positive; internally transformed via `ln(float_cap)`)
  - Any additional numeric Barra style columns (declared via `barra_columns: tuple[str, ...]`)
- `universes`: `dict[str, Sequence[str] | pd.DataFrame]` mapping universe name to either:
  - a static list/set of `stock_code`s, or
  - a dynamic membership table with columns `(date, stock_code, in_universe)` (`1`/`True` = member).
  Default universe `"all_a"` uses `listed == 1` and A-share code validation.
- `benchmark_df`: Optional DataFrame with `(date, return)` or `(date, close)` + `benchmark_name`. When omitted, engine uses **same-universe equal-weight benchmark** (`benchmark_kind="same_universe_equal_weight"`, `is_official_index=False`) and explicitly labels it as non-index.
- `snapshot_meta`: `SnapshotMeta` recording `as_of_date`, `snapshot_version`, `price_through`, `calendar_through`, `data_origin`, `notes`.

---

## 2. Public Configuration Dataclasses

```python
@dataclass(frozen=True)
class SnapshotMeta:
    as_of_date: str | None = None
    snapshot_version: str | None = None
    calendar_through: str | None = None
    price_through: str | None = None
    data_origin: str = "unspecified"
    notes: tuple[str, ...] = ()

@dataclass(frozen=True)
class CostModel:
    buy_fee: float = 0.0003          # Commission (buy)
    sell_fee: float = 0.0003         # Commission (sell)
    stamp_duty: float = 0.0005       # Sell-side stamp duty
    slippage_bps: float = 5.0        # One-way slippage in bps (5 bps = 0.0005)
    short_borrow_annual: float = 0.0 # Optional annualized borrow cost for short leg
    note: str = "Close-to-close theoretical execution with proportional turnover cost; ignores limit-up/down, suspension, and market impact."

@dataclass(frozen=True)
class LabConfig:
    start: str | None = None
    end: str | None = None
    obs_freq: str = "daily"                          # 'daily' | 'weekly' | 'monthly' | 'quarterly'
    horizons: tuple[int, ...] = (1, 5, 10, 20, 60)   # Trading-day holding horizons (custom positive ints allowed)
    rebalance_freq: str = "monthly"                  # 'daily' | 'weekly' | 'biweekly' | 'monthly' | 'quarterly' | 'every_n'
    rebalance_every_n: int | None = None             # Required when rebalance_freq == 'every_n'
    closed_natural_periods: bool = True              # True matches legacy natural period boundary rule
    execution_mode: str = "close_to_close"           # 'close_to_close' | 'next_close_to_close'
    neutralization_modes: tuple[str, ...] = ("raw",) # 'raw' | 'industry' | 'market_cap' | 'industry_cap' | 'barra' | 'industry_barra'
    barra_columns: tuple[str, ...] = ()
    quantiles: tuple[int, ...] = (5, 10)             # Layered portfolio group counts
    direction: int = 1                               # +1 (higher factor = long) or -1 (lower factor = long)
    min_stocks: int = 20                             # Minimum valid stocks per cross-section (>= 3)
    rolling_window: int = 20                         # Rolling IC/ICIR window (in valid observation periods)
    recent_window: int = 20                          # Recent stability window (in valid observation periods)
    autocorr_lags: tuple[int, ...] = (1, 5, 20)      # Cross-sectional factor autocorrelation lags (in obs steps)
    hac_max_lag: int | None = None                   # None -> auto overlap lag max(0, horizon - 1) for daily, scaled by obs step
    cost_model: CostModel = CostModel()
    universes: tuple[str, ...] = ("all_a",)
    benchmark_name: str | None = None                # Set only when official benchmark_df is supplied
    include_legacy_rankic: bool = False              # Also compute legacy rankic_engine parity comparison
```

---

## 3. Public Module Exports (`plugins.xyquant.shared.factor_lab_engine`)

### 3.1 Core Facade (`engine.py`)
- `FactorLabEngine(factor_df, market_df, *, calendar=None, exposures_df=None, universes=None, benchmark_df=None, snapshot_meta=None, authorized_codes=None)`
  - `.evaluate_factor(factor_name: str, config: LabConfig) -> FactorResearchResult`
  - `.evaluate_factors(factor_names: Sequence[str], config: LabConfig) -> dict[str, FactorResearchResult]`
  - `.compare_neutralizations(factor_name: str, config: LabConfig, *, universe: str = "all_a") -> pd.DataFrame`
  - `.compare_universes(factor_name: str, config: LabConfig, *, mode: str = "raw") -> pd.DataFrame`
  - `.run_legacy_parity(factor_name: str, *, start: str, end: str, frequency: str, pool: str = "all_a", codes: Sequence[str] = (), min_stocks: int = 20) -> LegacyParityResult`
- `FactorResearchResult` (dataclass)
  - `factor_name: str`
  - `config: LabConfig`
  - `metadata: dict[str, Any]` (includes `as_of_date`, `snapshot_version`, `obs_date_range`, `return_end_range`, `sample_denominators`, `missingness`, `cost_limitations`, `benchmark_info`, `warnings`)
  - `results: dict[tuple[str, str], ModeUniverseResult]` keyed by `(universe_name, neutralization_mode)`
  - `.get(universe: str = "all_a", mode: str = "raw") -> ModeUniverseResult`
  - `.to_downstream_payload(universe: str = "all_a", mode: str = "raw", horizon: int | None = None) -> dict[str, Any]`
  - `.summary_table() -> pd.DataFrame`

### 3.2 Per-(Universe, Neutralization) Result (`ModeUniverseResult`)
- `universe: str`
- `neutralization_mode: str`
- `neutralization_diagnostics: pd.DataFrame` (`date, n_input, n_valid, n_dropped_exposure, r2, status`)
- `ic_by_horizon: dict[int, ICAnalysisResult]`
- `ic_decay: pd.DataFrame` (`horizon, valid_periods, invalid_periods, immature_periods, mean_rank_ic, std_rank_ic, rank_icir, rank_positive_ratio, mean_pearson_ic, pearson_icir, nw_tstat, nw_pvalue, naive_tstat, naive_pvalue, nw_lag, mean_valid_stocks`)
- `autocorrelation: AutocorrResult` (`period_df`, `summary_df`)
- `quantiles: dict[int, QuantileBacktestResult]` (keyed by `n_groups`, e.g., `5` and `10`)
- `legacy_parity: LegacyParityResult | None`
- `warnings: list[str]`

### 3.3 Independent Reusable Sub-Modules
Each block can be imported and called independently without `FactorLabEngine`:

1. **`contracts.py`**:
   - `DataContractError`
   - `iso_date(value)`, `normalize_code(value)`, `is_a_share(code)`
   - `SnapshotMeta`, `CostModel`, `LabConfig`
   - `validate_factor_df(df)`, `validate_market_df(df)`, `validate_exposures_df(df)`
2. **`calendar.py`**:
   - `OBSERVATION_FREQS`, `REBALANCE_FREQS`
   - `legacy_period_pairs(calendar, start, end, frequency, calendar_through)`
   - `select_observation_dates(calendar, start, end, obs_freq, *, calendar_through=None, closed_natural_periods=True)`
   - `select_rebalance_dates(calendar, start, end, rebalance_freq, *, every_n=None, calendar_through=None)`
   - `build_horizon_schedule(calendar, obs_dates, horizon, *, price_through=None, execution_mode="close_to_close")`
   - `compute_forward_returns(price_wide, schedule)`
3. **`neutralize.py`**:
   - `NEUTRALIZATION_MODES`
   - `neutralize_cross_section(factor_s, *, mode, industry=None, float_cap=None, barra=None, min_stocks=20)`
   - `neutralize_panel(factor_wide, *, mode, industry_wide=None, float_cap_wide=None, barra_panels=None, min_stocks=20)`
4. **`ic_stats.py`**:
   - `ICAnalysisResult`, `AutocorrResult`
   - `compute_cross_section_ic(factor_s, return_s, *, min_stocks=20)`
   - `newey_west_tstat(values, *, max_lag=None)`
   - `compute_ic_series(factor_wide, price_wide, listed_wide, calendar, schedule, *, universe_mask=None, min_stocks=20, authorized_codes=None)`
   - `summarize_ic_series(period_df, *, horizon=1, overlap_lag=None, rolling_window=20, recent_window=20)`
   - `compute_ic_decay(factor_wide, price_wide, listed_wide, calendar, obs_dates, horizons, ...)`
   - `compute_factor_autocorrelation(factor_wide, obs_dates, *, lags=(1, 5, 20), universe_mask=None, min_stocks=20)`
5. **`portfolio.py`**:
   - `QuantileBacktestResult`
   - `assign_quantiles(factor_s, n_groups=5)`
   - `run_quantile_backtest(factor_wide, price_wide, listed_wide, calendar, rebalance_dates, *, n_groups=5, universe_mask=None, direction=1, min_stocks=20, cost_model=None, benchmark_returns=None, benchmark_name=None, execution_mode="close_to_close")`
6. **`legacy_compat.py`**:
   - `LegacyParityResult`
   - `run_legacy_rankic_comparison(...)`

---

## 4. Downstream Handoff Contract (`to_downstream_payload`)

Guaranteed keys for `factor-selection`, `factor-synthesis`, `factor-screening`, and backtesting:
- `factor_name`, `universe`, `neutralization_mode`, `horizon`
- `period_ic`: DataFrame with `signal_date, entry_date, return_end_date, horizon, status, reason, is_mature, n_pool, n_valid, n_missing_factor, n_missing_price, n_undeterminable_return, n_exit_delisted, n_exit_unknown_listed, unknown_universe, coverage, rank_ic, pearson_ic`
- `ic_summary`: dict (all scalar IC/ICIR/positive_ratio/HAC t-stat/p-value/sample stats/undeterminable return count)
- `ic_decay`: DataFrame across all horizons
- `yearly_stability`: DataFrame by year
- `recent_stability`: dict for recent window
- `autocorrelation_summary`: DataFrame by lag
- `quantile_summary`: dict keyed by `n_groups` -> `status`, `leg_status`, `group_summary`, `monotonicity`, `portfolio_summary`, `rebalance_log`, `unpriceable_events`, `benchmark_info`, `cost_model`
- `portfolio_daily_returns`: dict keyed by `n_groups` -> DataFrame with `date, is_rebalance, n_valid, n_unpriceable_holdings, unpriceable_legs, unpriceable_codes, unpriceable_reasons, group_1..group_G (gross/net/turnover/cost), long_gross, long_net, short_gross, short_net, long_short_gross, long_short_net, equal_weight_gross, equal_weight_net, benchmark_return, long_excess_gross, long_excess_net, long_turnover, short_turnover, ew_turnover`
- `rebalance_log`: dict keyed by `n_groups` -> DataFrame of per-rebalance signal/execution dates, valid counts, two-sided buy/sell turnovers, standalone bottom-group long costs (`short_cost`), actual directional short-leg sell-to-open/buy-to-cover turnovers & costs (`short_leg_sell_open_turnover`, `short_leg_buy_cover_turnover`, `short_leg_cost`), and combined `ls_cost`
- `unpriceable_events`: dict keyed by `n_groups` -> DataFrame (`date, leg, stock_code, reason`) recording every unpriceable holding event that halted a NAV chain
- `portfolio_status`: dict keyed by `n_groups` -> `'complete' | 'incomplete_unpriceable' | 'no_result'`
- `return_endpoints`: dict with `obs_date_range`, `return_end_range`, `price_through`, maturity counts, and `total_undeterminable_return_obs`
- `metadata`: as-of date, snapshot version, sample denominators, missingness, benchmark disclaimer (`is_official_index`, `benchmark_kind`, `benchmark_label`), cost limitations, warnings.

---

## 5. Mathematical & Edge-Case Invariants

1. **No lookahead / strict alignment**: Factor at `signal_date` is aligned only with forward return from `entry_date` to `return_end_date` (`entry_date < return_end_date`). Immature tail dates (`return_end_date` missing or `> price_through`) have `is_mature=False, status='incomplete'`, excluded from realized IC summary, and explicitly counted.
2. **Rank ties & exact identities**: Average rank (`method='average'`). Identical ranks -> exact `1.0`; exact reversed ranks -> exact `-1.0` (matching legacy `rankic_engine.py`).
3. **Constants, NaNs, small samples**: Zero-variance factor or return -> `status='invalid', reason='constant_vector', rank_ic=None, pearson_ic=None` (never `0.0`). Fewer than `min_stocks` -> `status='invalid', reason='insufficient_stocks'`. Non-finite values or non-positive prices -> excluded without forward-fill.
4. **Overlap-robust significance**: Newey-West HAC standard error with Bartlett kernel; default lag accounts for horizon overlap (`max(0, horizon - 1)` on daily observations). Both HAC and naive t-stats/p-values are reported.
5. **Realistic weight-drift turnover & directional short/long costs**: Between rebalance dates, holdings weights drift with realized daily asset returns; turnover at rebalance is measured from drifted pre-rebalance weights to target weights. Standalone bottom group (`group_1` / `short_*`) preserves long-only performance, whereas the Long-Short short leg (`short_leg_cost` -> `long_short_net`) charges `sell_cost_rate` on short increases (sell-to-open) and `buy_cost_rate` on short decreases (buy-to-cover) per stock, plus daily borrow cost.
6. **Unpriceable holdings halt NAV chains**: If a held security has a missing/non-positive price, `listed == 0` (delisted unsettled), or `listed == NaN` (unknown status), affected legs and dependent composites halt permanently from that date onward (`NaN` daily returns, no 0-fill, no renormalization, no auto-revival, no complete-period summary stats); unaffected legs and pre-halt history (`pre_halt_history`) are preserved with explicit `status='incomplete_unpriceable'` and `unpriceable_events`.
7. **Honest benchmark labeling**: Without an explicit official index series, the engine uses same-universe equal-weight returns and explicitly marks `is_official_index=False`, `benchmark_kind="same_universe_equal_weight"`.
