# Factor Selection Engine Public API Specification (Frozen v1.0)

Package path: `plugins/xyquant/shared/factor_selection_engine`
Runtime dependencies: Python 3.10+, `numpy`, `pandas`, and read-only reuse of `plugins.xyquant.shared.factor_lab_engine` (zero `scipy`/`statsmodels` dependency).

This specification is frozen for Phase 2 client entrypoints (`factor-selection` CLI/skill) and Phase 3 downstream consumers (`factor-synthesis`, `factor-screening`, and backtesting).

---

## 1. Input Contract & Physical Isolation Guarantees

`factor_selection_engine` consumes the same unified logical tables as `factor_lab_engine`:
- `factor_df`: `(date, stock_code, factor, value)`
- `market_df`: `(date, stock_code, adj_close, listed)`
- Optional: `calendar`, `exposures_df`, `universes`, `benchmark_df`, `snapshot_meta`, `authorized_codes`
- Optional selection metadata:
  - `factor_categories: Mapping[str, str] | None` (factor -> category label)
  - `baseline_factors: Sequence[str]` (existing baseline factors for stepwise incremental testing)
  - `fixed_directions: Mapping[str, int] | None` (optional explicit `+1`/`-1` overrides)

### Physical Isolation Invariants (Zero Lookahead)
1. **Strict as-of physical slicing**: Before ANY metric calculation, direction determination, clustering, orthogonalization, or weight fitting on a selection split ending at `as_of_date`, all tables (`factor_df`, `market_df`, `exposures_df`, `universes`, `benchmark_df`, `calendar`) are physically sliced to `date <= as_of_date`, with `price_through = as_of_date` and `calendar_through = as_of_date`.
2. **Return endpoint & embargo enforcement**: Any signal date whose `return_end_date > as_of_date` is marked immature/incomplete by `factor_lab_engine` and excluded. Between `train_end -> val_start` (or `test_start`) and `val_end -> test_start`, a strict `embargo_days >= horizon` (or user-configured `>= 0` with explicit warning if `< horizon`) trading-day gap is enforced.
3. **No full-period summaries**: Selection never reads full-period summaries that include validation or test dates. Perturbing test-period prices, factors, or exposures leaves the selected roster, directions, weights, and `spec_sha256` bit-for-bit identical.
4. **Freeze-before-evaluate**: OOS evaluation requires an immutable `FrozenSelectionSpec` whose `spec_sha256` binds `(selected_factors, directions, weights, weighting_scheme, selection_as_of, config_digest, data_version_digest)`.

---

## 2. Public Dataclasses (`contracts.py`)

```python
@dataclass(frozen=True)
class SplitSpec:
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    val_start: str | None = None
    val_end: str | None = None
    embargo_days: int = 5  # Trading-day gap between adjacent splits

@dataclass(frozen=True)
class RollingSpec:
    train_window_days: int = 120
    test_window_days: int = 20
    step_days: int = 20
    embargo_days: int = 5
    expanding: bool = False  # False=rolling window, True=expanding window
    val_window_days: int = 0

@dataclass(frozen=True)
class SelectionCriteria:
    allowed_categories: tuple[str, ...] | None = None
    max_per_category: int | None = None
    min_valid_periods: int = 20
    min_coverage: float | None = 0.5
    min_mean_valid_stocks: float | None = None
    min_abs_rank_ic: float | None = 0.01
    min_rank_icir: float | None = 0.1
    min_positive_ratio: float | None = 0.5
    min_nw_tstat: float | None = None
    min_monotonicity: float | None = None
    min_long_net_ann_return: float | None = None
    min_long_net_sharpe: float | None = None
    min_yearly_positive_fraction: float | None = None
    min_yearly_rank_ic: float | None = None
    min_recent_rank_ic: float | None = None
    min_recent_rank_icir: float | None = None
    max_long_turnover: float | None = None
    require_complete_portfolio: bool = True
    # Redundancy & incremental testing
    max_cs_corr: float | None = 0.7
    max_ret_corr: float | None = 0.7
    min_corr_periods: int = 10
    enable_incremental_test: bool = True
    min_incremental_ic: float | None = 0.005
    min_incremental_icir: float | None = None
    min_incremental_nw_tstat: float | None = None
    max_selected: int | None = None

@dataclass(frozen=True)
class SelectionConfig:
    lab_config: LabConfig
    target_horizon: int = 5
    universe: str = "all_a"
    neutralization_mode: str = "raw"
    quantile_groups: int = 5
    criteria: SelectionCriteria = SelectionCriteria()
    weighting_scheme: str = "icir"  # 'equal' | 'ic' | 'icir'
    standardize_method: str = "rank_zscore"  # 'rank_zscore' | 'zscore'
    min_factor_availability: float = 0.5  # Min fraction of selected factors present per stock (no silent 0-imputation)
    score_weights: tuple[float, float, float] = (0.5, 0.3, 0.2)  # (icir, abs_ic, monotonicity) for deterministic ranking
    allow_short_embargo: bool = False  # If False, raises when embargo_days < target_horizon

@dataclass(frozen=True)
class FrozenSelectionSpec:
    selected_factors: tuple[str, ...]
    directions: dict[str, int]
    weights: dict[str, float]
    weighting_scheme: str
    standardize_method: str
    target_horizon: int
    universe: str
    neutralization_mode: str
    selection_as_of: str
    train_range: tuple[str, str]
    val_range: tuple[str, str] | None
    config_digest: str
    data_version_digest: str
    spec_sha256: str
    is_empty: bool
    n_candidates_tested: int
    n_attempts: int
    baseline_factors: tuple[str, ...] = ()
    min_factor_availability: float = 0.5
```

---

## 3. Public Functions & Results

### 3.1 Single-Window Selection (`selector.py`)
- `run_selection(factor_df, market_df, split: SplitSpec, config: SelectionConfig, *, calendar=None, exposures_df=None, universes=None, benchmark_df=None, snapshot_meta=None, authorized_codes=None, factor_categories=None, baseline_factors=(), fixed_directions=None, candidate_factors=None) -> SelectionResult`
- `SelectionResult`:
  - `frozen_spec: FrozenSelectionSpec`
  - `candidate_audit: pd.DataFrame` (ALL candidates with `factor_name, category, direction, status, elimination_stage, elimination_reason, rank_order, score, cluster_id, redundant_with, attempt_index, total_candidates_tested, train_*, val_*, resid_rank_ic, resid_rank_icir, resid_nw_tstat`)
  - `cs_corr_matrix: pd.DataFrame` (train-only cross-sectional rank correlation)
  - `ret_corr_matrix: pd.DataFrame` (train-only per-period IC correlation)
  - `clusters: dict[int, list[str]]`
  - `incremental_log: pd.DataFrame`
  - `metadata: dict[str, Any]` (split boundaries, as-of date, embargo, attempts, data version digest, warnings)

### 3.2 Freeze-Verified OOS Evaluation (`evaluator.py`)
- `evaluate_frozen_selection(frozen_spec: FrozenSelectionSpec, factor_df, market_df, *, eval_start: str, eval_end: str, config: SelectionConfig, calendar=None, exposures_df=None, universes=None, benchmark_df=None, snapshot_meta=None, authorized_codes=None, all_candidate_directions: Mapping[str, int] | None = None, enforce_embargo_days: int | None = None) -> OOSEvaluationResult`
- `OOSEvaluationResult`:
  - `status: str` (`'evaluated' | 'empty_selection' | 'no_result'`)
  - `frozen_spec: FrozenSelectionSpec`
  - `eval_range: tuple[str, str]`
  - `selected_composite: dict[str, Any] | None` (full `to_downstream_payload()` of frozen-weighted composite)
  - `equal_weight_composite: dict[str, Any] | None` (equal-weight selected composite benchmark)
  - `raw_all_composite: dict[str, Any] | None` (all-candidate equal-weight baseline)
  - `per_factor_oos: pd.DataFrame` (retains poor OOS results honestly!)
  - `comparison_table: pd.DataFrame` (side-by-side: `selected_weighted` vs `selected_equal_weight` vs `raw_all_candidates`)
  - `composite_coverage_log: pd.DataFrame` (daily stock coverage & missing-factor drops; no silent truncation)
  - `warnings: list[str]`

### 3.3 Rolling Selection & Downstream Export (`rolling.py`)
- `run_rolling_selection(factor_df, market_df, rolling: RollingSpec, config: SelectionConfig, *, ...) -> RollingSelectionResult`
  - `windows: list[RollingWindowResult]` (each with its own physically isolated `SelectionResult` + `OOSEvaluationResult`)
  - `window_summary: pd.DataFrame`
  - `roster_stability: pd.DataFrame` (selection frequency per factor across rolling windows)
  - `stitched_oos_ic: pd.DataFrame`
  - `stitched_oos_summary: dict[str, Any]`
  - `warnings: list[str]`
- `export_downstream_rules(selection_result: SelectionResult, oos_result: OOSEvaluationResult | None = None) -> dict[str, Any]`
  - Guaranteed keys for `factor-synthesis`, `factor-screening`, and backtesting:
    - `frozen_spec` (dict with `spec_sha256`, `config_digest`, `data_version_digest`, `selected_factors`, `directions`, `weights`)
    - `synthesis_recipe` (`factors`, `directions`, `weights`, `standardize_method`, `neutralization_mode`, `min_factor_availability`, `missing_policy`)
    - `screening_rules` (list of per-factor rule dicts with train & OOS diagnostics)
    - `feature_transform_limitations` (explicit list of transformation, missingness, coverage, and cost constraints; never silently truncated)
    - `audit_summary` (`n_candidates_tested`, `n_selected`, `n_eliminated`, `n_attempts`, `elimination_breakdown`)

### 3.4 Standalone Reusable Blocks
- `isolation.py`: `slice_as_of(...)`, `validate_split_isolation(...)`, `generate_rolling_windows(...)`
- `correlation.py`: `compute_cross_section_corr_matrix(...)`, `compute_factor_return_corr_matrix(...)`, `cluster_and_deduplicate(...)`, `orthogonalize_factor_panel(...)`, `run_stepwise_incremental_test(...)`
