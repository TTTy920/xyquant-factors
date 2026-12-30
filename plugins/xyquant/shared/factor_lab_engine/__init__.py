"""Modular, reusable factor research engine for XYQuantPlugin (Frozen Public API v1.0)."""
from .calendar import (
    build_horizon_schedule,
    compute_forward_returns,
    legacy_period_pairs,
    select_observation_dates,
    select_rebalance_dates,
    validate_calendar,
)
from .contracts import (
    CostModel,
    DataContractError,
    EXECUTION_MODES,
    LabConfig,
    NEUTRALIZATION_MODES,
    OBSERVATION_FREQS,
    REBALANCE_FREQS,
    SnapshotMeta,
    is_a_share,
    iso_date,
    normalize_code,
    validate_exposures_df,
    validate_factor_df,
    validate_market_df,
)
from .engine import FactorLabEngine, FactorResearchResult, ModeUniverseResult
from .ic_stats import (
    AutocorrResult,
    ICAnalysisResult,
    compute_actual_overlap_lag,
    compute_cross_section_ic,
    compute_factor_autocorrelation,
    compute_ic_decay,
    compute_ic_series,
    default_overlap_lag,
    newey_west_tstat,
    student_t_two_sided_pvalue,
    summarize_ic_series,
)
from .legacy_compat import LegacyParityResult, run_legacy_rankic_comparison
from .neutralize import neutralize_cross_section, neutralize_panel
from .portfolio import QuantileBacktestResult, assign_quantiles, run_quantile_backtest

__all__ = [
    # Contracts & config
    "DataContractError",
    "OBSERVATION_FREQS",
    "REBALANCE_FREQS",
    "EXECUTION_MODES",
    "NEUTRALIZATION_MODES",
    "SnapshotMeta",
    "CostModel",
    "LabConfig",
    "iso_date",
    "normalize_code",
    "is_a_share",
    "validate_factor_df",
    "validate_market_df",
    "validate_exposures_df",
    # Calendar & alignment
    "validate_calendar",
    "legacy_period_pairs",
    "select_observation_dates",
    "select_rebalance_dates",
    "build_horizon_schedule",
    "compute_forward_returns",
    # Neutralization
    "neutralize_cross_section",
    "neutralize_panel",
    # IC & statistical analysis
    "ICAnalysisResult",
    "AutocorrResult",
    "compute_cross_section_ic",
    "compute_ic_series",
    "summarize_ic_series",
    "compute_ic_decay",
    "compute_factor_autocorrelation",
    "newey_west_tstat",
    "student_t_two_sided_pvalue",
    "default_overlap_lag",
    "compute_actual_overlap_lag",
    # Portfolio & quantile layering
    "QuantileBacktestResult",
    "assign_quantiles",
    "run_quantile_backtest",
    # Legacy parity
    "LegacyParityResult",
    "run_legacy_rankic_comparison",
    # Facade
    "FactorLabEngine",
    "FactorResearchResult",
    "ModeUniverseResult",
]
